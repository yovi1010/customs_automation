"""Tests for packet review summaries built from validation reports."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    PacketReviewIssueCard,
    PacketReviewIssueSection,
    PacketReviewStatus,
    build_packet_review_summary,
)


def _issue(
    issue_id: str,
    severity: DocumentValidationSeverity,
    *,
    field_key: str = "invoice.invoice_number",
    document: str = "synthetic_invoice.pdf",
    page_range: list[int] | None = None,
    message: str = "Synthetic reviewer-facing validation issue.",
    evidence_snippets: list[str] | None = None,
    suggested_action: str = "Review the synthetic issue.",
) -> DocumentValidationIssue:
    """Return a synthetic validation issue."""

    return DocumentValidationIssue(
        issue_id=issue_id,
        severity=severity,
        field_key=field_key,
        document=document,
        page_range=page_range or [],
        message=message,
        evidence_snippets=evidence_snippets or [],
        suggested_action=suggested_action,
    )


def test_pass_without_issues_maps_to_ready_and_omits_empty_sections() -> None:
    """A clean validation report should become ready without empty section shells."""

    report = DocumentValidationReport(status=DocumentValidationStatus.PASS)

    summary = build_packet_review_summary(report)

    assert summary.status == PacketReviewStatus.READY
    assert summary.validation_status == DocumentValidationStatus.PASS
    assert summary.can_process is True
    assert summary.issue_count == 0
    assert summary.blocking_issue_count == 0
    assert summary.review_issue_count == 0
    assert summary.issues == []
    assert summary.issue_sections == []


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
    assert [issue.issue_id for issue in summary.issues] == ["missing_fact:invoice.invoice_number"]


def test_blocking_issues_map_to_blocked() -> None:
    """Blocking validation output should surface as blocked."""

    blocking_issue = _issue(
        "missing_primary_goods_invoice",
        DocumentValidationSeverity.BLOCKING,
        field_key="document.primary_goods_document",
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
    assert [issue.issue_id for issue in summary.issues] == ["missing_primary_goods_invoice"]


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


def test_issue_cards_preserve_reviewer_facing_fields_and_section() -> None:
    """Issue cards should copy all reviewer-facing validation issue fields."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _issue(
                "invoice_total_mismatch",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.total_amount",
                document="synthetic_invoice.pdf",
                page_range=[2, 3],
                message="Synthetic invoice total differs from goods total.",
                evidence_snippets=["Goods 1250.00", "Invoice 1450.00"],
                suggested_action="Review freight, tax, and discount fields.",
            )
        ],
        review_issue_count=1,
    )

    summary = build_packet_review_summary(report)

    card = summary.issues[0]
    assert isinstance(card, PacketReviewIssueCard)
    assert card.issue_id == "invoice_total_mismatch"
    assert card.severity == DocumentValidationSeverity.REVIEW_REQUIRED
    assert card.field_key == "invoice.total_amount"
    assert card.document == "synthetic_invoice.pdf"
    assert card.page_range == [2, 3]
    assert card.message == "Synthetic invoice total differs from goods total."
    assert card.evidence_snippets == ["Goods 1250.00", "Invoice 1450.00"]
    assert card.suggested_action == "Review freight, tax, and discount fields."
    assert card.section == PacketReviewIssueSection.TOTALS
    assert summary.issue_sections[0].issues == [card]


def test_summary_orders_issue_cards_by_section_and_severity() -> None:
    """Sections should be stable and blocking cards should lead within a section."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            _issue(
                "primary_invoice_review",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="document.primary_goods_document",
            ),
            _issue(
                "primary_invoice_note",
                DocumentValidationSeverity.INFO,
                field_key="document.primary_goods_document",
            ),
            _issue(
                "missing_primary_goods_invoice",
                DocumentValidationSeverity.BLOCKING,
                field_key="document.primary_goods_document",
            ),
            _issue(
                "invoice_total_mismatch",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.total_amount",
            ),
        ],
        blocking_issue_count=1,
        review_issue_count=2,
        can_process=False,
    )

    summary = build_packet_review_summary(report)

    assert [issue.issue_id for issue in summary.issues] == [
        "missing_primary_goods_invoice",
        "primary_invoice_review",
        "primary_invoice_note",
        "invoice_total_mismatch",
    ]
    assert [section.section for section in summary.issue_sections] == [
        PacketReviewIssueSection.PRIMARY_INVOICE,
        PacketReviewIssueSection.TOTALS,
    ]
    assert [
        issue.issue_id
        for section in summary.issue_sections
        if section.section == PacketReviewIssueSection.PRIMARY_INVOICE
        for issue in section.issues
    ] == [
        "missing_primary_goods_invoice",
        "primary_invoice_review",
        "primary_invoice_note",
    ]


def test_summary_output_is_deterministic_snapshot() -> None:
    """A mixed synthetic report should produce a stable serialized summary."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            _issue(
                "missing_fact:invoice.invoice_number",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.invoice_number",
                page_range=[1],
                message="Invoice number is missing.",
                evidence_snippets=["Invoice header is blank."],
                suggested_action="Confirm the invoice number.",
            ),
            _issue(
                "primary_invoice_review",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="document.primary_goods_document",
                document="synthetic_invoice_b.pdf",
                page_range=[2],
                message="Primary invoice candidate requires confirmation.",
                evidence_snippets=["Candidate B marked primary."],
                suggested_action="Confirm invoice selection.",
            ),
            _issue(
                "ocr_quality:synthetic_invoice.pdf:1",
                DocumentValidationSeverity.INFO,
                field_key="ocr.quality",
                page_range=[1],
                message="OCR score is acceptable but annotated.",
                evidence_snippets=["Score 0.82"],
                suggested_action="No action unless values look incorrect.",
            ),
            _issue(
                "missing_primary_goods_invoice",
                DocumentValidationSeverity.BLOCKING,
                field_key="document.primary_goods_document",
                document="",
                message="No primary goods invoice selected.",
                suggested_action="Select a primary goods invoice.",
            ),
            _issue(
                "ocr_routing_review:synthetic_invoice.pdf",
                DocumentValidationSeverity.BLOCKING,
                field_key="ocr.routing",
                page_range=[1],
                message="OCR routing blocks processing.",
                evidence_snippets=["Manual OCR routing."],
                suggested_action="Review OCR routing.",
            ),
        ],
        blocking_issue_count=2,
        review_issue_count=2,
        can_process=False,
        requires_primary_invoice_confirmation=True,
    )

    summary = build_packet_review_summary(report)

    assert summary.model_dump(mode="json") == {
        "status": "blocked",
        "validation_status": "blocked",
        "can_process": False,
        "issue_count": 5,
        "blocking_issue_count": 2,
        "review_issue_count": 2,
        "requires_primary_invoice_confirmation": True,
        "document_checklist": {"items": []},
        "issues": [
            {
                "issue_id": "missing_primary_goods_invoice",
                "severity": "blocking",
                "field_key": "document.primary_goods_document",
                "document": "",
                "page_range": [],
                "message": "No primary goods invoice selected.",
                "evidence_snippets": [],
                "suggested_action": "Select a primary goods invoice.",
                "section": "primary_invoice",
            },
            {
                "issue_id": "primary_invoice_review",
                "severity": "review_required",
                "field_key": "document.primary_goods_document",
                "document": "synthetic_invoice_b.pdf",
                "page_range": [2],
                "message": "Primary invoice candidate requires confirmation.",
                "evidence_snippets": ["Candidate B marked primary."],
                "suggested_action": "Confirm invoice selection.",
                "section": "primary_invoice",
            },
            {
                "issue_id": "ocr_routing_review:synthetic_invoice.pdf",
                "severity": "blocking",
                "field_key": "ocr.routing",
                "document": "synthetic_invoice.pdf",
                "page_range": [1],
                "message": "OCR routing blocks processing.",
                "evidence_snippets": ["Manual OCR routing."],
                "suggested_action": "Review OCR routing.",
                "section": "ocr_quality",
            },
            {
                "issue_id": "ocr_quality:synthetic_invoice.pdf:1",
                "severity": "info",
                "field_key": "ocr.quality",
                "document": "synthetic_invoice.pdf",
                "page_range": [1],
                "message": "OCR score is acceptable but annotated.",
                "evidence_snippets": ["Score 0.82"],
                "suggested_action": "No action unless values look incorrect.",
                "section": "ocr_quality",
            },
            {
                "issue_id": "missing_fact:invoice.invoice_number",
                "severity": "review_required",
                "field_key": "invoice.invoice_number",
                "document": "synthetic_invoice.pdf",
                "page_range": [1],
                "message": "Invoice number is missing.",
                "evidence_snippets": ["Invoice header is blank."],
                "suggested_action": "Confirm the invoice number.",
                "section": "invoice_facts",
            },
        ],
        "issue_sections": [
            {
                "section": "primary_invoice",
                "issue_count": 2,
                "issues": [
                    {
                        "issue_id": "missing_primary_goods_invoice",
                        "severity": "blocking",
                        "field_key": "document.primary_goods_document",
                        "document": "",
                        "page_range": [],
                        "message": "No primary goods invoice selected.",
                        "evidence_snippets": [],
                        "suggested_action": "Select a primary goods invoice.",
                        "section": "primary_invoice",
                    },
                    {
                        "issue_id": "primary_invoice_review",
                        "severity": "review_required",
                        "field_key": "document.primary_goods_document",
                        "document": "synthetic_invoice_b.pdf",
                        "page_range": [2],
                        "message": "Primary invoice candidate requires confirmation.",
                        "evidence_snippets": ["Candidate B marked primary."],
                        "suggested_action": "Confirm invoice selection.",
                        "section": "primary_invoice",
                    },
                ],
            },
            {
                "section": "ocr_quality",
                "issue_count": 2,
                "issues": [
                    {
                        "issue_id": "ocr_routing_review:synthetic_invoice.pdf",
                        "severity": "blocking",
                        "field_key": "ocr.routing",
                        "document": "synthetic_invoice.pdf",
                        "page_range": [1],
                        "message": "OCR routing blocks processing.",
                        "evidence_snippets": ["Manual OCR routing."],
                        "suggested_action": "Review OCR routing.",
                        "section": "ocr_quality",
                    },
                    {
                        "issue_id": "ocr_quality:synthetic_invoice.pdf:1",
                        "severity": "info",
                        "field_key": "ocr.quality",
                        "document": "synthetic_invoice.pdf",
                        "page_range": [1],
                        "message": "OCR score is acceptable but annotated.",
                        "evidence_snippets": ["Score 0.82"],
                        "suggested_action": "No action unless values look incorrect.",
                        "section": "ocr_quality",
                    },
                ],
            },
            {
                "section": "invoice_facts",
                "issue_count": 1,
                "issues": [
                    {
                        "issue_id": "missing_fact:invoice.invoice_number",
                        "severity": "review_required",
                        "field_key": "invoice.invoice_number",
                        "document": "synthetic_invoice.pdf",
                        "page_range": [1],
                        "message": "Invoice number is missing.",
                        "evidence_snippets": ["Invoice header is blank."],
                        "suggested_action": "Confirm the invoice number.",
                        "section": "invoice_facts",
                    }
                ],
            },
        ],
        "review_questions": [],
    }


def test_build_packet_review_summary_does_not_mutate_input_report() -> None:
    """Building and mutating the summary should not alter the source report."""

    source_issue = _issue(
        "origin_country_mismatch",
        DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="country.origin_country",
        page_range=[4, 5],
        evidence_snippets=["Origin DE", "Line origin FR"],
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[source_issue],
        review_issue_count=1,
    )
    original_report_payload = report.model_dump(mode="json")

    summary = build_packet_review_summary(report)
    summary.issues[0].page_range.append(99)
    summary.issues[0].evidence_snippets.append("Mutated summary evidence.")

    assert report.model_dump(mode="json") == original_report_payload
    assert source_issue.page_range == [4, 5]
    assert source_issue.evidence_snippets == ["Origin DE", "Line origin FR"]


def test_packet_consistency_issues_route_to_stable_sections() -> None:
    """Prefixed consistency issues should route to stable review sections."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _issue(
                "packet_consistency:value_mismatch:invoice_total_vs_line_sum",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.total_amount",
            ),
            _issue(
                "packet_consistency:origin_mismatch:country_origin",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="country.origin_country",
            ),
            _issue(
                "packet_consistency:field_mismatch:transport_route",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="transport.route_to",
            ),
            _issue(
                "packet_consistency:weight_mismatch:gross_weight",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="package.gross_weight",
            ),
            _issue(
                "packet_consistency:semantic_goods_conflict:description",
                DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="packet.consistency",
            ),
        ],
        review_issue_count=5,
    )

    summary = build_packet_review_summary(report)

    assert [section.section for section in summary.issue_sections] == [
        PacketReviewIssueSection.TOTALS,
        PacketReviewIssueSection.ORIGIN,
        PacketReviewIssueSection.TRANSPORT,
        PacketReviewIssueSection.PACKING,
        PacketReviewIssueSection.OTHER,
    ]
    assert [issue.section for issue in summary.issues] == [
        PacketReviewIssueSection.TOTALS,
        PacketReviewIssueSection.ORIGIN,
        PacketReviewIssueSection.TRANSPORT,
        PacketReviewIssueSection.PACKING,
        PacketReviewIssueSection.OTHER,
    ]
