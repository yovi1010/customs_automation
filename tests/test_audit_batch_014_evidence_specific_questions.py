"""AUDIT-BATCH-014 evidence-specific reviewer question regressions."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommand,
    ReviewCommandType,
)
from customs_assistant.batch.document_intelligence.review_questions import (
    ReviewImpactDomain,
    build_evidence_specific_review_questions,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
)


def _issue(
    issue_id: str,
    *,
    field_key: str,
    document: str,
    page: int,
    candidates: list[str],
    action: str,
) -> DocumentValidationIssue:
    return DocumentValidationIssue(
        issue_id=issue_id,
        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
        field_key=field_key,
        document=document,
        page_range=[page],
        message=f"Conflicting or legally material candidates for {field_key}.",
        evidence_snippets=candidates,
        suggested_action=action,
    )


def test_set8_questions_name_evidence_candidates_and_downstream_impact() -> None:
    report = DocumentValidationReport(
        issues=[
            _issue(
                "origin_evidence_china",
                field_key="country.origin_country",
                document="certificate_of_origin.pdf",
                page=1,
                candidates=["CN — certificate states China", "missing — invoice has no origin"],
                action="Confirm the non-preferential origin evidenced by the certificate.",
            ),
            _issue(
                "classification_concentration_threshold",
                field_key="goods.acid_concentration_percent",
                document="certificate_of_analysis.pdf",
                page=1,
                candidates=["85.19% — tested result", "85% — invoice description"],
                action="Confirm which concentration governs the product identity.",
            ),
            _issue(
                "valuation_terminal_charge_scope",
                field_key="valuation.terminal_charge_scope",
                document="terminal_invoice.pdf",
                page=1,
                candidates=["BGN 803.06 — customs-value addition", "BGN 803.06 — VAT-base only"],
                action="Confirm the route and destination scope of the terminal charge.",
            ),
            _issue(
                "taric_historical_suspension_conditions",
                field_key="taric.historical_suspension_conditions",
                document="commercial_invoice.pdf",
                page=1,
                candidates=["0% autonomous suspension", "5.5% third-country duty"],
                action="Confirm that the product and declaration date meet the historical suspension conditions.",
            ),
        ]
    )

    questions = build_evidence_specific_review_questions(report)

    assert [question.field_key for question in questions] == [
        "country.origin_country",
        "goods.acid_concentration_percent",
        "valuation.terminal_charge_scope",
        "taric.historical_suspension_conditions",
    ]
    for question in questions:
        assert question.evidence[0].document
        assert question.evidence[0].page_range == [1]
        assert len(question.conflicting_candidates) == 2
        assert question.downstream_impact
        assert question.field_key in question.question
        assert question.evidence[0].document in question.question
        assert "page 1" in question.question

    assert ReviewImpactDomain.ORIGIN in questions[0].downstream_impact
    assert ReviewImpactDomain.CLASSIFICATION in questions[1].downstream_impact
    assert ReviewImpactDomain.VALUATION in questions[2].downstream_impact
    assert ReviewImpactDomain.DUTY in questions[3].downstream_impact


def test_arrangement_specific_question_requires_applicable_evidence() -> None:
    irrelevant = _issue(
        "missing_origin",
        field_key="country.origin_country",
        document="certificate_of_origin.pdf",
        page=1,
        candidates=["CN", "unknown"],
        action="Check A.TR customs-union treatment.",
    )
    applicable = irrelevant.model_copy(
        update={
            "issue_id": "atr_certificate_status",
            "document": "A.TR.pdf",
            "evidence_snippets": ["A.TR no ATR-001", "not validated"],
        }
    )

    assert build_evidence_specific_review_questions(DocumentValidationReport(issues=[irrelevant])) == []
    assert len(build_evidence_specific_review_questions(DocumentValidationReport(issues=[applicable]))) == 1


def test_issue_resolution_requires_complete_audit_and_invalidation_payload() -> None:
    common = {
        "command_id": "resolve-1",
        "idempotency_key": "idem-resolve-1",
        "command_type": ReviewCommandType.RESOLVE_ISSUE,
        "actor_id": "reviewer-1",
        "occurred_at": datetime(2026, 7, 14, tzinfo=UTC),
        "expected_revision": 0,
        "reason": "Confirmed against certificate evidence.",
        "target_id": "origin_evidence_china",
        "before_value": "unknown",
        "after_value": "CN",
        "observation_ids": ["obs-origin-certificate-page-1"],
        "invalidated_domains": [ReviewImpactDomain.ORIGIN, ReviewImpactDomain.DUTY],
    }

    command = PacketReviewCommand(**common)
    assert command.actor_id == "reviewer-1"
    assert command.before_value == "unknown"
    assert command.after_value == "CN"
    assert command.observation_ids == ("obs-origin-certificate-page-1",)
    assert command.invalidated_domains == (
        ReviewImpactDomain.ORIGIN,
        ReviewImpactDomain.DUTY,
    )

    for missing in ("before_value", "after_value", "observation_ids", "invalidated_domains"):
        with pytest.raises(ValidationError):
            PacketReviewCommand(**{key: value for key, value in common.items() if key != missing})
