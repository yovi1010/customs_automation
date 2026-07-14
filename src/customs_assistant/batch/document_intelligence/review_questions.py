"""Evidence-specific reviewer questions for packet validation issues."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.validation import (
        DocumentValidationIssue,
        DocumentValidationReport,
    )


class ReviewImpactDomain(StrEnum):
    """Downstream domain that must be reconsidered after a resolution."""

    DECLARATION_LINES = "declaration_lines"
    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TARIC_NTM = "taric_ntm"
    DUTY = "duty"
    READINESS = "readiness"
    XML = "xml"


class ReviewQuestionEvidence(BaseModel):
    """Source location supporting a material reviewer question."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document: str
    page_range: list[int] = Field(default_factory=list)
    evidence_snippets: list[str] = Field(default_factory=list)


class EvidenceSpecificReviewQuestion(BaseModel):
    """One source-located question with explicit candidates and impact."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    question_id: str
    field_key: str
    question: str
    conflicting_candidates: list[str] = Field(min_length=2)
    evidence: list[ReviewQuestionEvidence] = Field(min_length=1)
    downstream_impact: list[ReviewImpactDomain] = Field(min_length=1)


def build_evidence_specific_review_questions(
    report: DocumentValidationReport,
) -> list[EvidenceSpecificReviewQuestion]:
    """Build deterministic evidence-specific questions from reviewable issues."""

    questions: list[EvidenceSpecificReviewQuestion] = []
    for issue in report.issues:
        candidates = _candidates(issue)
        if (
            not issue.field_key
            or not issue.document
            or not issue.page_range
            or len(candidates) < 2
            or not _arrangement_prompt_is_applicable(issue)
        ):
            continue
        impact = _downstream_impact(issue.field_key)
        location = _location(issue.document, issue.page_range)
        candidate_text = " versus ".join(candidates)
        action = issue.suggested_action.strip() or f"Confirm or correct {issue.field_key}."
        questions.append(
            EvidenceSpecificReviewQuestion(
                question_id=f"review-question:{issue.issue_id}",
                field_key=issue.field_key,
                question=(
                    f"{action} Field {issue.field_key}; source {location}; "
                    f"candidates: {candidate_text}; downstream impact: "
                    f"{', '.join(domain.value for domain in impact)}."
                ),
                conflicting_candidates=candidates,
                evidence=[
                    ReviewQuestionEvidence(
                        document=issue.document,
                        page_range=list(issue.page_range),
                        evidence_snippets=list(issue.evidence_snippets),
                    )
                ],
                downstream_impact=impact,
            )
        )
    return questions


def _candidates(issue: DocumentValidationIssue) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in issue.evidence_snippets if value.strip()))


def _arrangement_prompt_is_applicable(issue: DocumentValidationIssue) -> bool:
    searchable = " ".join(
        (
            issue.issue_id,
            issue.document,
            issue.message,
            *issue.evidence_snippets,
        )
    ).casefold()
    action = issue.suggested_action.casefold()
    if "a.tr" in action or "atr" in action:
        return "a.tr" in searchable or "atr" in searchable
    return True


def _downstream_impact(field_key: str) -> list[ReviewImpactDomain]:
    key = field_key.casefold()
    if key.startswith(("country.", "origin.")):
        return [ReviewImpactDomain.ORIGIN, ReviewImpactDomain.DUTY, ReviewImpactDomain.XML]
    if key.startswith(("goods.", "classification.")):
        return [
            ReviewImpactDomain.DECLARATION_LINES,
            ReviewImpactDomain.CLASSIFICATION,
            ReviewImpactDomain.TARIC_NTM,
            ReviewImpactDomain.DUTY,
            ReviewImpactDomain.XML,
        ]
    if key.startswith("valuation."):
        return [ReviewImpactDomain.VALUATION, ReviewImpactDomain.DUTY, ReviewImpactDomain.XML]
    if key.startswith("taric."):
        return [ReviewImpactDomain.TARIC_NTM, ReviewImpactDomain.DUTY, ReviewImpactDomain.XML]
    return [ReviewImpactDomain.READINESS, ReviewImpactDomain.XML]


def _location(document: str, page_range: list[int]) -> str:
    if len(page_range) == 1:
        return f"{document} page {page_range[0]}"
    return f"{document} pages {page_range[0]}-{page_range[-1]}"
