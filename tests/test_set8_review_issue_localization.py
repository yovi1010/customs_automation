"""SET8-010 regression tests for localized, source-aware review issues."""

from __future__ import annotations

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang, t_strict
from app.pages.batch.fasthtml_routes import (
    ValidationSummaryPanel,
    _packet_review_issue_card,
    _segment_eligibility_labels,
)
from customs_assistant.batch.document_intelligence import (
    DocumentPageSegment,
    DocumentRole,
    DocumentType,
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    build_packet_review_summary,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    build_review_queue,
)


@pytest.fixture(autouse=True)
def _reset_locale() -> None:
    set_lang("en")


def _schema_issue(*, page: int = 2, evidence: str = "Synthetic row anchor") -> DocumentValidationIssue:
    return DocumentValidationIssue(
        issue_id="schema_validation_error:row-2",
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key="goods.line_items",
        document="set8-invoice.pdf",
        page_range=[page],
        message="Field verification disputed: 1 validation error for GoodsLine",
        evidence_snippets=[evidence],
        suggested_action="Fix Pydantic field line_items",
    )


def test_bg_validation_uses_stable_guidance_and_safe_audit_metadata() -> None:
    """Raw schema vocabulary must not become primary Bulgarian guidance."""

    set_lang("bg")
    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[_schema_issue()],
        review_issue_count=1,
    )

    html = to_xml(ValidationSummaryPanel(report))

    assert "Field verification disputed" not in html
    assert "Pydantic" not in html
    assert "GoodsLine" not in html
    assert "set8-invoice.pdf" in html
    assert "Редове със стоки" in html
    assert "Последствие:" in html
    assert "Действие:" in html
    assert "schema_validation_error" in html
    assert "SchemaValidationError" in html


def test_packet_issue_card_never_falls_back_to_raw_internal_copy() -> None:
    """Packet cards should use the same code-driven localized presenter."""

    set_lang("bg")
    card = build_packet_review_summary(
        DocumentValidationReport(
            status=DocumentValidationStatus.REVIEW_REQUIRED,
            issues=[_schema_issue()],
            review_issue_count=1,
        )
    ).issues[0]

    html = to_xml(_packet_review_issue_card(card))

    assert "Field verification disputed" not in html
    assert "Fix Pydantic" not in html
    assert "Документ: set8-invoice.pdf" in html
    assert "Поле или ред: Редове със стоки" in html
    assert "Последствие:" in html
    assert "Действие:" in html


def test_segment_eligibility_labels_are_localized_without_english_fallback() -> None:
    """Reviewer-visible segment badges should not expose route literals."""

    set_lang("bg")
    labels = _segment_eligibility_labels(
        DocumentPageSegment(
            segment_id="set8-p2",
            source_file_id=8,
            parent_filename="set8.pdf",
            filename="set8.pdf#pages=2",
            text="Synthetic transit item list",
            document_type=DocumentType.TRANSIT_ITEM_LIST,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            confidence=0.8,
            page_range=[2],
        )
    )

    joined = " ".join(labels)
    assert "Not eligible as primary goods invoice" not in joined
    assert "Не може да бъде основна фактура за стоки" in joined  # noqa: RUF001
    assert "Подпомага проверката на транспорта" in joined


def test_summary_deduplicates_exact_issue_and_retains_distinct_source_anchor() -> None:
    """Only exact code/document/field/source duplicates should collapse."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _schema_issue(evidence="first anchor"),
            _schema_issue(evidence="second anchor"),
            _schema_issue(page=3, evidence="distinct page anchor"),
        ],
        review_issue_count=3,
    )

    summary = build_packet_review_summary(report)

    assert summary.issue_count == 2
    assert summary.review_issue_count == 2
    assert summary.issues[0].evidence_snippets == ["first anchor", "second anchor"]
    assert [card.page_range for card in summary.issues] == [[2], [3]]


def test_review_queue_deduplication_retains_distinct_sources() -> None:
    """Queue deduplication must retain the source-specific reviewer actions."""

    report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        issues=[
            _schema_issue(evidence="first anchor"),
            _schema_issue(evidence="second anchor"),
            _schema_issue(page=3, evidence="distinct page anchor"),
        ],
        review_issue_count=3,
    )

    queue = build_review_queue(report)

    assert queue.review_required_count == 2
    assert queue.items[0].evidence_snippets == ["first anchor", "second anchor"]
    assert [item.source_references[0].page_range for item in queue.items] == [[2], [3]]


def test_missing_reviewer_translation_key_fails_closed() -> None:
    """Strict review copy must fail tests instead of humanizing internal keys."""

    with pytest.raises(KeyError, match="Missing translation key"):
        t_strict("batch.review_issue_missing_translation", lang="bg")
