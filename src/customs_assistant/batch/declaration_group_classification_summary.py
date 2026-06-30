"""Group-level classification summaries for declaration line review."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import BaseModel, Field

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.core.models import ConfidenceLevel


class GroupClassificationSummaryStatus(StrEnum):
    """Review status for a grouped classification summary."""

    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"
    NOT_CHECKED = "not_checked"


class GroupClassificationQuestionPriority(StrEnum):
    """Reviewer question priority for grouped classification review."""

    NORMAL = "normal"
    HIGH = "high"


class GroupClassificationQuestionSource(StrEnum):
    """Source workflow that produced a grouped classification question."""

    CANDIDATE_CONFLICT = "candidate_conflict"
    MISSING_ATTRIBUTE = "missing_attribute"
    CHAPTER_PROMPT = "chapter_prompt"
    CLARIFICATION = "clarification"
    REVIEW_ACTION = "review_action"
    MISSING_WORKBENCH = "missing_workbench"


class GroupClassificationCandidateSummary(BaseModel):
    """Candidate TARIC code aggregated across a review group.

    Args:
        taric_code: Normalized candidate HS/CN/TARIC code.
        description: Reviewer-facing candidate description.
        source: Source that produced the candidate, when known.
        reasoning: Primary candidate reasoning preserved from a workbench.
        evidence: Deduplicated candidate reasoning snippets across member lines.
        rank: Best reviewer-facing candidate rank across member lines.
        selected: Whether any member line currently selects this candidate.
        line_ids: Member line IDs where this candidate appears.
        selected_line_ids: Member line IDs where this candidate is selected.
    """

    taric_code: str
    description: str = ""
    source: DeclarationClassificationCandidateSource | None = None
    reasoning: str = ""
    evidence: list[str] = Field(default_factory=list)
    rank: int | None = None
    selected: bool = False
    line_ids: list[str] = Field(default_factory=list)
    selected_line_ids: list[str] = Field(default_factory=list)


class GroupClassificationReviewActionSummary(BaseModel):
    """Reviewer action aggregated across grouped declaration lines.

    Args:
        action_id: Stable action identifier from the line workbench.
        label: Human-readable reviewer action label.
        reason: Reviewer-facing reason for the action.
        blocking: Whether this action blocks advancement.
        line_ids: Member line IDs where this action appears.
    """

    action_id: str
    label: str
    reason: str
    blocking: bool = True
    line_ids: list[str] = Field(default_factory=list)


class GroupClassificationReviewQuestion(BaseModel):
    """Practical reviewer question for resolving group classification gaps.

    Args:
        question_id: Stable question identifier within the group summary.
        question: Reviewer-facing prompt or action text.
        source: Workflow source that produced the question.
        priority: Question priority for reviewer triage.
        line_ids: Member line IDs the question applies to.
        reason: Supporting reason or context for the question.
        blocking: Whether this question came from a blocking gate.
    """

    question_id: str
    question: str
    source: GroupClassificationQuestionSource
    priority: GroupClassificationQuestionPriority = GroupClassificationQuestionPriority.NORMAL
    line_ids: list[str] = Field(default_factory=list)
    reason: str = ""
    blocking: bool = False


class GroupClassificationSummary(BaseModel):
    """Reviewer-facing classification summary for one declaration line group.

    Args:
        group_id: Stable declaration line review group identifier.
        member_line_ids: Stable member line IDs preserved from the group.
        representative_description: First available member line description.
        selected_candidate: Shared selected candidate when member lines agree.
        top_candidates: Candidate codes aggregated across member lines.
        confidence: Conservative group confidence from member workbenches.
        status: Review status for the group classification summary.
        review_required: Whether human review is required before relying on it.
        missing_attributes: Deduplicated missing product facts.
        clarification_question: First classifier clarification question, if any.
        review_actions: Aggregated reviewer actions from line workbenches.
        bti_references: Deduplicated BTI references preserved for review.
        ecj_references: Deduplicated ECJ references preserved for review.
        review_questions: Questions and prompts reviewers should resolve.
        review_reasons: Deterministic reasons explaining the group status.
    """

    group_id: str
    member_line_ids: list[str] = Field(default_factory=list)
    representative_description: str = ""
    selected_candidate: GroupClassificationCandidateSummary | None = None
    top_candidates: list[GroupClassificationCandidateSummary] = Field(default_factory=list)
    confidence: ConfidenceLevel | None = None
    status: GroupClassificationSummaryStatus = GroupClassificationSummaryStatus.NOT_CHECKED
    review_required: bool = True
    missing_attributes: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    review_actions: list[GroupClassificationReviewActionSummary] = Field(default_factory=list)
    bti_references: list[str] = Field(default_factory=list)
    ecj_references: list[str] = Field(default_factory=list)
    review_questions: list[GroupClassificationReviewQuestion] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)


@dataclass
class _CandidateAccumulator:
    code: str
    description: str = ""
    source: DeclarationClassificationCandidateSource | None = None
    reasoning: str = ""
    rank: int | None = None
    line_ids: list[str] = field(default_factory=list)
    selected_line_ids: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)


@dataclass
class _ActionAccumulator:
    action_id: str
    label: str
    reason: str
    blocking: bool
    line_ids: list[str] = field(default_factory=list)


_GROUP_CODE_SOURCE_ORDER = {
    DeclarationLineGroupingCodeSource.SELECTED_TARIC: 0,
    DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE: 1,
    DeclarationLineGroupingCodeSource.NO_CODE: 2,
}
_CONFIDENCE_ORDER = {
    ConfidenceLevel.LOW: 0,
    ConfidenceLevel.MEDIUM: 1,
    ConfidenceLevel.HIGH: 2,
}
_SOURCE_ORDER = {
    None: 0,
    DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED: 1,
    DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED: 2,
    DeclarationClassificationCandidateSource.DETERMINISTIC_RULE: 3,
    DeclarationClassificationCandidateSource.MODEL_PRIMARY: 4,
    DeclarationClassificationCandidateSource.MODEL_ALTERNATIVE: 5,
}


def build_group_classification_summaries(
    groups: Sequence[DeclarationLineReviewGroup],
    workbenches: Sequence[DeclarationClassificationWorkbench],
) -> list[GroupClassificationSummary]:
    """Build deterministic reviewer summaries for declaration line groups.

    Args:
        groups: Declaration line review groups to summarize.
        workbenches: Line-level classification workbenches keyed by line ID.

    Returns:
        Group classification summaries sorted deterministically by grouping key.
    """

    workbench_by_line = _workbench_by_line_id(workbenches)
    return [
        _build_group_summary(group, workbench_by_line)
        for group in sorted(groups, key=_group_sort_key)
    ]


def _build_group_summary(
    group: DeclarationLineReviewGroup,
    workbench_by_line: dict[str, DeclarationClassificationWorkbench],
) -> GroupClassificationSummary:
    line_order = {line_id: index for index, line_id in enumerate(group.line_ids)}
    member_workbenches = [
        (line_id, workbench_by_line.get(line_id))
        for line_id in group.line_ids
    ]
    present_workbenches = [
        (line_id, workbench)
        for line_id, workbench in member_workbenches
        if workbench is not None
    ]
    missing_workbench_line_ids = [
        line_id
        for line_id, workbench in member_workbenches
        if workbench is None
    ]

    candidate_summaries = _candidate_summaries(present_workbenches, line_order)
    selected_codes_by_line = _selected_codes_by_line(present_workbenches)
    conflicting_candidates = _conflicting_selected_candidates(selected_codes_by_line)
    selected_candidate = _shared_selected_candidate(
        candidate_summaries,
        selected_codes_by_line,
        conflicting_candidates=conflicting_candidates,
    )
    missing_attributes = _missing_attributes(present_workbenches)
    chapter_prompts = _chapter_prompts(present_workbenches)
    clarification_questions = _clarification_questions(present_workbenches)
    review_actions = _review_action_summaries(present_workbenches, line_order)
    review_reasons = _review_reasons(
        group=group,
        missing_workbench_line_ids=missing_workbench_line_ids,
        selected_codes_by_line=selected_codes_by_line,
        conflicting_candidates=conflicting_candidates,
        candidate_summaries=candidate_summaries,
        missing_attributes=missing_attributes,
        review_actions=review_actions,
    )
    review_questions = _review_questions(
        group=group,
        missing_workbench_line_ids=missing_workbench_line_ids,
        selected_codes_by_line=selected_codes_by_line,
        conflicting_candidates=conflicting_candidates,
        missing_attributes=missing_attributes,
        chapter_prompts=chapter_prompts,
        clarification_questions=clarification_questions,
        review_actions=review_actions,
        line_order=line_order,
    )
    status = _status(
        group=group,
        present_workbenches=present_workbenches,
        missing_workbench_line_ids=missing_workbench_line_ids,
        conflicting_candidates=conflicting_candidates,
        missing_attributes=missing_attributes,
        chapter_prompts=chapter_prompts,
        clarification_questions=clarification_questions,
        review_actions=review_actions,
    )
    return GroupClassificationSummary(
        group_id=group.group_id,
        member_line_ids=list(group.line_ids),
        representative_description=_representative_description(group, present_workbenches),
        selected_candidate=selected_candidate,
        top_candidates=candidate_summaries,
        confidence=_group_confidence(present_workbenches),
        status=status,
        review_required=status is not GroupClassificationSummaryStatus.READY,
        missing_attributes=missing_attributes,
        clarification_question=clarification_questions[0] if clarification_questions else None,
        review_actions=review_actions,
        bti_references=_dedupe_text(
            reference
            for _, workbench in present_workbenches
            for reference in workbench.bti_references
        ),
        ecj_references=_dedupe_text(
            reference
            for _, workbench in present_workbenches
            for reference in workbench.ecj_references
        ),
        review_questions=review_questions,
        review_reasons=review_reasons,
    )


def _workbench_by_line_id(
    workbenches: Sequence[DeclarationClassificationWorkbench],
) -> dict[str, DeclarationClassificationWorkbench]:
    by_line: dict[str, DeclarationClassificationWorkbench] = {}
    for workbench in workbenches:
        by_line.setdefault(workbench.line_id, workbench)
    return by_line


def _candidate_summaries(
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
    line_order: dict[str, int],
) -> list[GroupClassificationCandidateSummary]:
    accumulators: dict[str, _CandidateAccumulator] = {}
    for line_id, workbench in present_workbenches:
        selected_candidate, selected_code = _selected_candidate_for_workbench(workbench)
        if selected_code:
            _add_candidate(
                accumulators,
                line_id=line_id,
                code=selected_code,
                candidate=selected_candidate,
                selected=True,
            )
        for candidate in workbench.candidates:
            code = _candidate_code(candidate.taric_code)
            if not code:
                continue
            _add_candidate(
                accumulators,
                line_id=line_id,
                code=code,
                candidate=candidate,
                selected=code == selected_code,
            )

    return [
        GroupClassificationCandidateSummary(
            taric_code=accumulator.code,
            description=accumulator.description,
            source=accumulator.source,
            reasoning=accumulator.reasoning,
            evidence=accumulator.evidence,
            rank=accumulator.rank,
            selected=bool(accumulator.selected_line_ids),
            line_ids=_sort_line_ids(accumulator.line_ids, line_order),
            selected_line_ids=_sort_line_ids(accumulator.selected_line_ids, line_order),
        )
        for accumulator in sorted(
            accumulators.values(),
            key=lambda accumulator: _candidate_sort_key(accumulator, line_order),
        )
    ]


def _add_candidate(
    accumulators: dict[str, _CandidateAccumulator],
    *,
    line_id: str,
    code: str,
    candidate: DeclarationClassificationCandidate | None,
    selected: bool,
) -> None:
    accumulator = accumulators.setdefault(code, _CandidateAccumulator(code=code))
    if line_id not in accumulator.line_ids:
        accumulator.line_ids.append(line_id)
    if selected and line_id not in accumulator.selected_line_ids:
        accumulator.selected_line_ids.append(line_id)
    if candidate is None:
        return

    if not accumulator.description and candidate.description:
        accumulator.description = candidate.description
    if accumulator.source is None:
        accumulator.source = candidate.source
    if not accumulator.reasoning and candidate.reasoning:
        accumulator.reasoning = candidate.reasoning
    if candidate.reasoning and candidate.reasoning not in accumulator.evidence:
        accumulator.evidence.append(candidate.reasoning)
    if accumulator.rank is None or candidate.rank < accumulator.rank:
        accumulator.rank = candidate.rank


def _selected_candidate_for_workbench(
    workbench: DeclarationClassificationWorkbench,
) -> tuple[DeclarationClassificationCandidate | None, str | None]:
    decision_code = _candidate_code(workbench.decision.selected_taric_code or "")
    if decision_code:
        for candidate in workbench.candidates:
            if _candidate_code(candidate.taric_code) == decision_code:
                return candidate, decision_code
        return None, decision_code
    for candidate in workbench.candidates:
        if candidate.selected:
            return candidate, _candidate_code(candidate.taric_code)
    if workbench.candidates:
        candidate = workbench.candidates[0]
        return candidate, _candidate_code(candidate.taric_code)
    return None, None


def _selected_codes_by_line(
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
) -> list[tuple[str, str]]:
    selected: list[tuple[str, str]] = []
    for line_id, workbench in present_workbenches:
        _, selected_code = _selected_candidate_for_workbench(workbench)
        if selected_code:
            selected.append((line_id, selected_code))
    return selected


def _conflicting_selected_candidates(selected_codes_by_line: list[tuple[str, str]]) -> bool:
    return len({code for _, code in selected_codes_by_line}) > 1


def _shared_selected_candidate(
    candidates: list[GroupClassificationCandidateSummary],
    selected_codes_by_line: list[tuple[str, str]],
    *,
    conflicting_candidates: bool,
) -> GroupClassificationCandidateSummary | None:
    if conflicting_candidates:
        return None
    selected_codes = _dedupe_text(code for _, code in selected_codes_by_line)
    if len(selected_codes) != 1:
        return None
    selected_code = selected_codes[0]
    for candidate in candidates:
        if candidate.taric_code == selected_code:
            return candidate
    return GroupClassificationCandidateSummary(
        taric_code=selected_code,
        selected=True,
        selected_line_ids=[line_id for line_id, code in selected_codes_by_line if code == selected_code],
        line_ids=[line_id for line_id, code in selected_codes_by_line if code == selected_code],
    )


def _missing_attributes(
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
) -> list[str]:
    return _dedupe_text(
        attribute
        for _, workbench in present_workbenches
        for attribute in workbench.missing_classification_attributes
    )


def _chapter_prompts(
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
) -> list[tuple[str, str]]:
    prompts: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line_id, workbench in present_workbenches:
        for prompt in workbench.chapter_attribute_prompts:
            normalized = _normalize_text_key(prompt)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            prompts.append((line_id, prompt.strip()))
    return prompts


def _clarification_questions(
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
) -> list[str]:
    return _dedupe_text(
        workbench.clarification_question
        for _, workbench in present_workbenches
        if workbench.clarification_required and workbench.clarification_question
    )


def _review_action_summaries(
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
    line_order: dict[str, int],
) -> list[GroupClassificationReviewActionSummary]:
    accumulators: dict[tuple[str, str, str, bool], _ActionAccumulator] = {}
    for line_id, workbench in present_workbenches:
        for action in workbench.review_actions:
            key = (
                action.action_id.strip(),
                action.label.strip(),
                action.reason.strip(),
                action.blocking,
            )
            accumulator = accumulators.setdefault(
                key,
                _ActionAccumulator(
                    action_id=key[0],
                    label=key[1],
                    reason=key[2],
                    blocking=key[3],
                ),
            )
            if line_id not in accumulator.line_ids:
                accumulator.line_ids.append(line_id)

    return [
        GroupClassificationReviewActionSummary(
            action_id=action.action_id,
            label=action.label,
            reason=action.reason,
            blocking=action.blocking,
            line_ids=_sort_line_ids(action.line_ids, line_order),
        )
        for action in sorted(
            accumulators.values(),
            key=lambda action: _action_sort_key(action, line_order),
        )
    ]


def _review_reasons(
    *,
    group: DeclarationLineReviewGroup,
    missing_workbench_line_ids: list[str],
    selected_codes_by_line: list[tuple[str, str]],
    conflicting_candidates: bool,
    candidate_summaries: list[GroupClassificationCandidateSummary],
    missing_attributes: list[str],
    review_actions: list[GroupClassificationReviewActionSummary],
) -> list[str]:
    reasons = list(group.review_reasons)
    if missing_workbench_line_ids:
        reasons.append(
            "Classification workbench output is missing for "
            f"{', '.join(missing_workbench_line_ids)}."
        )
    if conflicting_candidates:
        reasons.append(_candidate_conflict_reason(selected_codes_by_line))
    if not candidate_summaries and selected_codes_by_line:
        reasons.append("Selected classification code is present but no candidate evidence is available.")
    if not candidate_summaries and not selected_codes_by_line:
        reasons.append("No classification candidates are available for this group.")
    if missing_attributes:
        reasons.append(
            "Missing classification attributes: "
            f"{', '.join(missing_attributes)}."
        )
    reasons.extend(action.reason for action in review_actions if action.blocking and action.reason)
    return _dedupe_text(reasons)


def _review_questions(
    *,
    group: DeclarationLineReviewGroup,
    missing_workbench_line_ids: list[str],
    selected_codes_by_line: list[tuple[str, str]],
    conflicting_candidates: bool,
    missing_attributes: list[str],
    chapter_prompts: list[tuple[str, str]],
    clarification_questions: list[str],
    review_actions: list[GroupClassificationReviewActionSummary],
    line_order: dict[str, int],
) -> list[GroupClassificationReviewQuestion]:
    questions: list[GroupClassificationReviewQuestion] = []
    question_index_by_text: dict[str, int] = {}
    if missing_workbench_line_ids:
        _append_question(
            questions,
            question_index_by_text,
            question_id=f"{group.group_id}:missing-workbench",
            question=(
                "Run or attach classification workbench output for "
                f"{', '.join(missing_workbench_line_ids)} before group review."
            ),
            source=GroupClassificationQuestionSource.MISSING_WORKBENCH,
            line_ids=missing_workbench_line_ids,
            reason="Group classification was not checked for every member line.",
            line_order=line_order,
        )
    if conflicting_candidates:
        _append_question(
            questions,
            question_index_by_text,
            question_id=f"{group.group_id}:candidate-conflict",
            question=(
                "Which selected TARIC candidate should be used for this group: "
                f"{_candidate_conflict_details(selected_codes_by_line)}?"
            ),
            source=GroupClassificationQuestionSource.CANDIDATE_CONFLICT,
            line_ids=[line_id for line_id, _ in selected_codes_by_line],
            reason=_candidate_conflict_reason(selected_codes_by_line),
            line_order=line_order,
        )
    for attribute in missing_attributes:
        _append_question(
            questions,
            question_index_by_text,
            question_id=f"{group.group_id}:missing:{_slug(attribute)}",
            question=f"What is the {attribute} for the products in this group?",
            source=GroupClassificationQuestionSource.MISSING_ATTRIBUTE,
            line_ids=group.line_ids,
            reason=f"Missing classification attribute: {attribute}.",
            line_order=line_order,
        )
    for line_id, prompt in chapter_prompts:
        _append_question(
            questions,
            question_index_by_text,
            question_id=f"{group.group_id}:chapter-prompt:{_slug(prompt)}",
            question=prompt,
            source=GroupClassificationQuestionSource.CHAPTER_PROMPT,
            line_ids=[line_id],
            reason="Chapter-specific product attribute should be verified.",
            line_order=line_order,
        )
    for question in clarification_questions:
        _append_question(
            questions,
            question_index_by_text,
            question_id=f"{group.group_id}:clarification:{_slug(question)}",
            question=question,
            source=GroupClassificationQuestionSource.CLARIFICATION,
            line_ids=group.line_ids,
            reason="Classifier requested clarification.",
            line_order=line_order,
        )
    for action in review_actions:
        _append_question(
            questions,
            question_index_by_text,
            question_id=f"{group.group_id}:action:{_slug(action.action_id or action.label)}",
            question=_action_question(action),
            source=GroupClassificationQuestionSource.REVIEW_ACTION,
            priority=(
                GroupClassificationQuestionPriority.HIGH
                if action.blocking
                else GroupClassificationQuestionPriority.NORMAL
            ),
            line_ids=action.line_ids,
            reason=action.reason,
            blocking=action.blocking,
            line_order=line_order,
        )
    return questions


def _append_question(
    questions: list[GroupClassificationReviewQuestion],
    question_index_by_text: dict[str, int],
    *,
    question_id: str,
    question: str,
    source: GroupClassificationQuestionSource,
    line_ids: list[str],
    reason: str,
    line_order: dict[str, int],
    priority: GroupClassificationQuestionPriority = GroupClassificationQuestionPriority.NORMAL,
    blocking: bool = False,
) -> None:
    cleaned_question = question.strip()
    if not cleaned_question:
        return
    question_key = _normalize_text_key(cleaned_question)
    if question_key in question_index_by_text:
        index = question_index_by_text[question_key]
        existing = questions[index]
        merged_priority = (
            GroupClassificationQuestionPriority.HIGH
            if GroupClassificationQuestionPriority.HIGH in {existing.priority, priority}
            else GroupClassificationQuestionPriority.NORMAL
        )
        questions[index] = existing.model_copy(
            update={
                "priority": merged_priority,
                "line_ids": _merge_line_ids(existing.line_ids, line_ids, line_order),
                "blocking": existing.blocking or blocking,
            },
            deep=True,
        )
        return
    question_index_by_text[question_key] = len(questions)
    questions.append(
        GroupClassificationReviewQuestion(
            question_id=question_id,
            question=cleaned_question,
            source=source,
            priority=priority,
            line_ids=_sort_line_ids(line_ids, line_order),
            reason=reason,
            blocking=blocking,
        )
    )


def _status(
    *,
    group: DeclarationLineReviewGroup,
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
    missing_workbench_line_ids: list[str],
    conflicting_candidates: bool,
    missing_attributes: list[str],
    chapter_prompts: list[tuple[str, str]],
    clarification_questions: list[str],
    review_actions: list[GroupClassificationReviewActionSummary],
) -> GroupClassificationSummaryStatus:
    if not present_workbenches:
        return GroupClassificationSummaryStatus.NOT_CHECKED
    if any(action.blocking for action in review_actions):
        return GroupClassificationSummaryStatus.BLOCKED
    if (
        missing_workbench_line_ids
        or conflicting_candidates
        or missing_attributes
        or chapter_prompts
        or clarification_questions
        or review_actions
        or group.review_required
    ):
        return GroupClassificationSummaryStatus.NEEDS_REVIEW
    return GroupClassificationSummaryStatus.READY


def _group_confidence(
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
) -> ConfidenceLevel | None:
    if not present_workbenches:
        return None
    return min(
        (workbench.confidence for _, workbench in present_workbenches),
        key=lambda confidence: _CONFIDENCE_ORDER[confidence],
    )


def _representative_description(
    group: DeclarationLineReviewGroup,
    present_workbenches: list[tuple[str, DeclarationClassificationWorkbench]],
) -> str:
    for line in group.lines:
        if line.description.strip():
            return line.description.strip()
    for _, workbench in present_workbenches:
        if workbench.description.strip():
            return workbench.description.strip()
    return group.normalized_description_family


def _candidate_conflict_reason(selected_codes_by_line: list[tuple[str, str]]) -> str:
    return (
        "Conflicting selected TARIC candidates across group lines: "
        f"{_candidate_conflict_details(selected_codes_by_line)}."
    )


def _candidate_conflict_details(selected_codes_by_line: list[tuple[str, str]]) -> str:
    line_ids_by_code: dict[str, list[str]] = {}
    for line_id, code in selected_codes_by_line:
        line_ids_by_code.setdefault(code, []).append(line_id)
    return ", ".join(
        f"{code} ({', '.join(line_ids_by_code[code])})"
        for code in sorted(line_ids_by_code)
    )


def _action_question(action: GroupClassificationReviewActionSummary) -> str:
    if action.label and action.reason:
        return f"{action.label}: {action.reason}"
    return action.label or action.reason


def _group_sort_key(group: DeclarationLineReviewGroup) -> tuple[int, str, str, str]:
    return (
        _GROUP_CODE_SOURCE_ORDER[group.grouping_code_source],
        group.grouping_code or "",
        group.normalized_description_family,
        group.group_id,
    )


def _candidate_sort_key(
    accumulator: _CandidateAccumulator,
    line_order: dict[str, int],
) -> tuple[int, int, int, int, str]:
    first_line_order = min((line_order.get(line_id, 10_000) for line_id in accumulator.line_ids), default=10_000)
    return (
        -len(accumulator.selected_line_ids),
        accumulator.rank if accumulator.rank is not None else 10_000,
        _SOURCE_ORDER[accumulator.source],
        first_line_order,
        accumulator.code,
    )


def _action_sort_key(
    action: _ActionAccumulator,
    line_order: dict[str, int],
) -> tuple[int, int, str, str, str]:
    first_line_order = min((line_order.get(line_id, 10_000) for line_id in action.line_ids), default=10_000)
    return (
        0 if action.blocking else 1,
        first_line_order,
        action.action_id,
        action.label,
        action.reason,
    )


def _merge_line_ids(
    left: list[str],
    right: list[str],
    line_order: dict[str, int],
) -> list[str]:
    return _sort_line_ids([*left, *right], line_order)


def _sort_line_ids(line_ids: list[str], line_order: dict[str, int]) -> list[str]:
    return sorted(dict.fromkeys(line_ids), key=lambda line_id: (line_order.get(line_id, 10_000), line_id))


def _dedupe_text(values: Iterable[str | None]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = (value or "").strip()
        normalized = _normalize_text_key(text)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(text)
    return deduped


def _candidate_code(value: str) -> str:
    digits = _digits(value)
    return digits or value.strip()


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def _normalize_text_key(value: str) -> str:
    return " ".join(value.casefold().split())


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug[:64] or "question"
