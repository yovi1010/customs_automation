"""Tests for group-level declaration classification summaries."""

from __future__ import annotations

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationReviewAction,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_group_classification_summary import (
    GroupClassificationQuestionPriority,
    GroupClassificationQuestionSource,
    GroupClassificationSummaryStatus,
    build_group_classification_summaries,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.core.models import ConfidenceLevel


def test_consistent_candidates_show_shared_top_candidate() -> None:
    """A group with matching selected codes exposes one selected candidate."""

    group = _group(
        "group-polymer",
        ["line-001", "line-002"],
        descriptions={
            "line-001": "HDPE granules grade A",
            "line-002": "HDPE granules grade B",
        },
    )
    workbenches = [
        _workbench(
            "line-001",
            candidates=[
                _candidate(
                    "3901209000",
                    reasoning="Specific gravity evidence supports HDPE primary forms.",
                )
            ],
            selected_code="3901209000",
            confidence=ConfidenceLevel.HIGH,
        ),
        _workbench(
            "line-002",
            candidates=[
                _candidate(
                    "3901.20.90.00",
                    reasoning="Invoice and packing evidence align with HDPE granules.",
                )
            ],
            selected_code="3901209000",
            confidence=ConfidenceLevel.HIGH,
        ),
    ]

    summary = build_group_classification_summaries([group], workbenches)[0]

    assert summary.group_id == "group-polymer"
    assert summary.member_line_ids == ["line-001", "line-002"]
    assert summary.representative_description == "HDPE granules grade A"
    assert summary.status is GroupClassificationSummaryStatus.READY
    assert summary.review_required is False
    assert summary.confidence is ConfidenceLevel.HIGH
    assert summary.selected_candidate is not None
    assert summary.selected_candidate.taric_code == "3901209000"
    assert summary.top_candidates[0].taric_code == "3901209000"
    assert summary.top_candidates[0].line_ids == ["line-001", "line-002"]
    assert summary.top_candidates[0].selected_line_ids == ["line-001", "line-002"]
    assert "Specific gravity evidence supports HDPE primary forms." in summary.top_candidates[0].evidence


def test_conflicting_candidates_mark_group_review_required() -> None:
    """Disagreeing selected candidates remain review-required at group level."""

    group = _group(
        "group-conflict",
        ["line-001", "line-002"],
        grouping_code_source=DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE,
        grouping_code="39012090",
    )
    workbenches = [
        _workbench(
            "line-001",
            candidates=[_candidate("3901209000", description="HDPE in primary forms")],
            selected_code="3901209000",
        ),
        _workbench(
            "line-002",
            candidates=[_candidate("3917211000", description="Rigid pipes of polymers")],
            selected_code="3917211000",
        ),
    ]

    summary = build_group_classification_summaries([group], workbenches)[0]

    assert summary.status is GroupClassificationSummaryStatus.NEEDS_REVIEW
    assert summary.review_required is True
    assert summary.selected_candidate is None
    assert {candidate.taric_code for candidate in summary.top_candidates} == {
        "3901209000",
        "3917211000",
    }
    assert any("Conflicting selected TARIC candidates" in reason for reason in summary.review_reasons)
    conflict_questions = [
        question
        for question in summary.review_questions
        if question.source is GroupClassificationQuestionSource.CANDIDATE_CONFLICT
    ]
    assert len(conflict_questions) == 1
    assert "3901209000" in conflict_questions[0].question
    assert "3917211000" in conflict_questions[0].question


def test_missing_attributes_are_deduped_and_become_questions() -> None:
    """Missing product facts are deduped and surfaced as reviewer questions."""

    group = _group("group-missing", ["line-001", "line-002"])
    workbenches = [
        _workbench(
            "line-001",
            missing_attributes=["polymer density", "intended use"],
        ),
        _workbench(
            "line-002",
            missing_attributes=["Polymer density", "grade/application"],
        ),
    ]

    summary = build_group_classification_summaries([group], workbenches)[0]

    assert summary.status is GroupClassificationSummaryStatus.NEEDS_REVIEW
    assert summary.missing_attributes == [
        "polymer density",
        "intended use",
        "grade/application",
    ]
    missing_questions = [
        question
        for question in summary.review_questions
        if question.source is GroupClassificationQuestionSource.MISSING_ATTRIBUTE
    ]
    assert [question.line_ids for question in missing_questions] == [
        ["line-001", "line-002"],
        ["line-001", "line-002"],
        ["line-001", "line-002"],
    ]
    assert [question.priority for question in missing_questions] == [
        GroupClassificationQuestionPriority.NORMAL,
        GroupClassificationQuestionPriority.NORMAL,
        GroupClassificationQuestionPriority.NORMAL,
    ]
    assert [question.question for question in missing_questions] == [
        "What is the polymer density for the products in this group?",
        "What is the intended use for the products in this group?",
        "What is the grade/application for the products in this group?",
    ]


def test_chapter_prompts_and_clarification_are_preserved_as_questions() -> None:
    """Chapter prompts and classifier clarification text remain review questions."""

    chapter_prompt = "Polymer type: Confirm whether the goods are HDPE, LDPE, or another polymer."
    clarification = "Are the goods imported as granules in primary forms?"
    group = _group("group-prompts", ["line-001", "line-002"])
    workbenches = [
        _workbench(
            "line-001",
            chapter_prompts=[chapter_prompt],
            clarification_question=clarification,
        ),
        _workbench(
            "line-002",
            chapter_prompts=[chapter_prompt],
        ),
    ]

    summary = build_group_classification_summaries([group], workbenches)[0]

    assert summary.status is GroupClassificationSummaryStatus.NEEDS_REVIEW
    assert summary.clarification_question == clarification
    questions_by_source = {
        question.source: question.question
        for question in summary.review_questions
        if question.source
        in {
            GroupClassificationQuestionSource.CHAPTER_PROMPT,
            GroupClassificationQuestionSource.CLARIFICATION,
        }
    }
    assert questions_by_source[GroupClassificationQuestionSource.CHAPTER_PROMPT] == chapter_prompt
    assert questions_by_source[GroupClassificationQuestionSource.CLARIFICATION] == clarification


def test_blocking_review_actions_become_high_priority_questions() -> None:
    """Blocking action gates are preserved and promoted to high-priority questions."""

    group = _group("group-actions", ["line-001"])
    blocking_reason = "Declaration approval requires a complete 10-digit TARIC code."
    nonblocking_reason = "Source document wording appears to contain a typo."
    workbenches = [
        _workbench(
            "line-001",
            actions=[
                _action(
                    "declarable_taric_required",
                    "Select a declarable 10-digit TARIC code",
                    blocking_reason,
                    blocking=True,
                ),
                _action(
                    "source_document_description_typo",
                    "Review source-document description typo",
                    nonblocking_reason,
                    blocking=False,
                ),
            ],
        )
    ]

    summary = build_group_classification_summaries([group], workbenches)[0]

    assert summary.status is GroupClassificationSummaryStatus.BLOCKED
    assert [(action.action_id, action.blocking, action.line_ids) for action in summary.review_actions] == [
        ("declarable_taric_required", True, ["line-001"]),
        ("source_document_description_typo", False, ["line-001"]),
    ]
    questions_by_action = {
        question.question: question
        for question in summary.review_questions
        if question.source is GroupClassificationQuestionSource.REVIEW_ACTION
    }
    blocking_question = questions_by_action[
        f"Select a declarable 10-digit TARIC code: {blocking_reason}"
    ]
    nonblocking_question = questions_by_action[
        f"Review source-document description typo: {nonblocking_reason}"
    ]
    assert blocking_question.priority is GroupClassificationQuestionPriority.HIGH
    assert blocking_question.blocking is True
    assert nonblocking_question.priority is GroupClassificationQuestionPriority.NORMAL
    assert nonblocking_question.blocking is False


def test_bti_and_ecj_references_are_preserved_and_deduped() -> None:
    """Legal references from member workbenches are carried to the group summary."""

    group = _group("group-references", ["line-001", "line-002"])
    workbenches = [
        _workbench(
            "line-001",
            bti_references=["DEBTI-2024-001 - valid", "DEBTI-2024-001 - valid"],
            ecj_references=["C-123/24: Synthetic classification case"],
        ),
        _workbench(
            "line-002",
            bti_references=["FRBTI-2024-002 - valid"],
            ecj_references=[
                "C-123/24: Synthetic classification case",
                "C-456/24: Synthetic polymer case",
            ],
        ),
    ]

    summary = build_group_classification_summaries([group], workbenches)[0]

    assert summary.bti_references == [
        "DEBTI-2024-001 - valid",
        "FRBTI-2024-002 - valid",
    ]
    assert summary.ecj_references == [
        "C-123/24: Synthetic classification case",
        "C-456/24: Synthetic polymer case",
    ]


def test_output_order_is_deterministic_by_grouping_key() -> None:
    """Summaries sort by grouping source, code, description, and group ID."""

    groups = [
        _group(
            "group-no-code",
            ["line-004"],
            grouping_code_source=DeclarationLineGroupingCodeSource.NO_CODE,
            grouping_code=None,
            description_family="uncoded spare",
        ),
        _group(
            "group-selected-b",
            ["line-002"],
            grouping_code_source=DeclarationLineGroupingCodeSource.SELECTED_TARIC,
            grouping_code="8501101000",
            description_family="electric motor",
        ),
        _group(
            "group-printed",
            ["line-003"],
            grouping_code_source=DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE,
            grouping_code="40169300",
            description_family="rubber gasket",
        ),
        _group(
            "group-selected-a",
            ["line-001"],
            grouping_code_source=DeclarationLineGroupingCodeSource.SELECTED_TARIC,
            grouping_code="8413308000",
            description_family="fuel pump",
        ),
    ]
    workbenches = [
        _workbench("line-004", candidates=[]),
        _workbench("line-003", candidates=[_candidate("4016930000")], selected_code="4016930000"),
        _workbench("line-002", candidates=[_candidate("8501101000")], selected_code="8501101000"),
        _workbench("line-001", candidates=[_candidate("8413308000")], selected_code="8413308000"),
    ]

    summaries = build_group_classification_summaries(groups, list(reversed(workbenches)))

    assert [summary.group_id for summary in summaries] == [
        "group-selected-a",
        "group-selected-b",
        "group-printed",
        "group-no-code",
    ]


def _group(
    group_id: str,
    line_ids: list[str],
    *,
    descriptions: dict[str, str] | None = None,
    grouping_code_source: DeclarationLineGroupingCodeSource = DeclarationLineGroupingCodeSource.SELECTED_TARIC,
    grouping_code: str | None = "3901209000",
    description_family: str = "synthetic polymer",
    review_required: bool = False,
    review_reasons: list[str] | None = None,
) -> DeclarationLineReviewGroup:
    lines = [
        _line(
            line_id,
            description=(descriptions or {}).get(line_id, "Synthetic HDPE granules"),
        )
        for line_id in line_ids
    ]
    return DeclarationLineReviewGroup(
        group_id=group_id,
        grouping_code_source=grouping_code_source,
        grouping_code=grouping_code,
        normalized_description_family=description_family,
        line_ids=line_ids,
        lines=lines,
        line_count=len(line_ids),
        review_required=review_required,
        review_reasons=review_reasons or [],
    )


def _line(line_id: str, *, description: str) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description=description,
        hs_code="39012090",
    )


def _workbench(
    line_id: str,
    *,
    candidates: list[DeclarationClassificationCandidate] | None = None,
    selected_code: str | None = "3901209000",
    confidence: ConfidenceLevel = ConfidenceLevel.HIGH,
    missing_attributes: list[str] | None = None,
    chapter_prompts: list[str] | None = None,
    clarification_question: str | None = None,
    actions: list[DeclarationClassificationReviewAction] | None = None,
    bti_references: list[str] | None = None,
    ecj_references: list[str] | None = None,
) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id=line_id,
        source_line_id=f"src-{line_id}",
        description="Synthetic classification workbench",
        candidates=candidates
        if candidates is not None
        else [_candidate(selected_code or "3901209000")],
        confidence=confidence,
        missing_classification_attributes=missing_attributes or [],
        bti_references=bti_references or [],
        ecj_references=ecj_references or [],
        chapter_attribute_prompts=chapter_prompts or [],
        clarification_required=clarification_question is not None,
        clarification_question=clarification_question,
        review_actions=actions or [],
        decision=DeclarationClassificationDecision(selected_taric_code=selected_code),
    )


def _candidate(
    taric_code: str,
    *,
    rank: int = 1,
    description: str = "Synthetic TARIC candidate",
    source: DeclarationClassificationCandidateSource = (
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    ),
    reasoning: str = "Synthetic evidence supports this candidate.",
    selected: bool = True,
) -> DeclarationClassificationCandidate:
    return DeclarationClassificationCandidate(
        rank=rank,
        taric_code=taric_code,
        description=description,
        source=source,
        reasoning=reasoning,
        selected=selected,
    )


def _action(
    action_id: str,
    label: str,
    reason: str,
    *,
    blocking: bool,
) -> DeclarationClassificationReviewAction:
    return DeclarationClassificationReviewAction(
        action_id=action_id,
        label=label,
        reason=reason,
        blocking=blocking,
    )
