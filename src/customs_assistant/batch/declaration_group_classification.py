"""Group-level declaration classification approval helpers."""

from __future__ import annotations

from collections.abc import Sequence  # noqa: TC003
from datetime import datetime  # noqa: TC003
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationWorkbench,
    approve_declaration_classification,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    DeclarationLineReviewGroup,
)
from customs_assistant.batch.taric_enrichment import (  # noqa: TC001
    DeclarationTaricEnrichment,
    DeclarationTaricReviewAction,
    PreferentialOpportunity,
)
from customs_assistant.core.models import TaricAdditionalCode, TaricMeasureRisk  # noqa: TC001


class DeclarationGroupTaricDecisionType(StrEnum):
    """Group TARIC decision type recorded for audit."""

    MANUAL_OVERRIDE = "manual_taric_override"


class DeclarationGroupTaricDownstreamStatus(StrEnum):
    """Downstream TARIC/NTM enrichment state after group review."""

    NOT_CHECKED = "not_checked"
    CHECKED_NO_ISSUES = "checked_no_issues"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"


class DeclarationGroupTaricEnrichmentStatus(BaseModel):
    """Group-level TARIC/NTM enrichment status summary.

    Args:
        group_id: Declaration line review group identifier.
        member_line_ids: Stable member line IDs preserved from the group.
        status: Conservative group enrichment status.
        review_required: Whether human review is required before relying on it.
        missing_line_ids: Group member line IDs without enrichment.
        line_enrichments: Per-line enrichments preserved in member-line order.
        measure_risks: TARIC measure risks preserved from line enrichments.
        additional_codes: Additional TARIC codes preserved from line enrichments.
        preferential_opportunities: Preferential or suspension opportunities.
        review_actions: TARIC review actions preserved from line enrichments.
        blocking_action_count: Number of blocking TARIC review actions.
        regulatory_summaries: Per-line regulatory summaries.
        review_reasons: Reviewer-facing reasons for non-clean statuses.
    """

    group_id: str
    member_line_ids: list[str] = Field(default_factory=list)
    status: DeclarationGroupTaricDownstreamStatus = (
        DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    )
    review_required: bool = True
    missing_line_ids: list[str] = Field(default_factory=list)
    line_enrichments: list[DeclarationTaricEnrichment] = Field(default_factory=list)
    measure_risks: list[TaricMeasureRisk] = Field(default_factory=list)
    additional_codes: list[TaricAdditionalCode] = Field(default_factory=list)
    preferential_opportunities: list[PreferentialOpportunity] = Field(default_factory=list)
    review_actions: list[DeclarationTaricReviewAction] = Field(default_factory=list)
    blocking_action_count: int = 0
    regulatory_summaries: list[str] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)


class DeclarationGroupTaricOriginalCandidateReference(BaseModel):
    """Original candidate preserved when a manual group override is recorded.

    Args:
        line_id: Member declaration line that carried the candidate.
        candidate_rank: Reviewer-facing candidate rank on that line.
        taric_code: Candidate code as it appeared in the workbench.
        source: Source that produced the candidate.
        description: Reviewer-facing candidate description.
        reasoning: Candidate reasoning preserved for audit.
        selected: Whether the candidate was selected before the override.
    """

    line_id: str
    candidate_rank: int = Field(ge=1)
    taric_code: str
    source: DeclarationClassificationCandidateSource
    description: str = ""
    reasoning: str = ""
    selected: bool = False

    @field_validator("line_id", "taric_code")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("candidate reference text fields must not be blank")
        return stripped


class DeclarationGroupTaricManualOverride(BaseModel):
    """Audit contract for a manual group-level TARIC override.

    Args:
        group_id: Declaration line review group identifier.
        decision_type: Explicit marker distinguishing this from candidate approval.
        taric_code: Manually entered 10-digit TARIC code.
        reviewer: Reviewer identity or role label.
        reason: Reviewer reason for entering a non-candidate TARIC code.
        decided_at: Timestamp supplied by the caller for audit determinism.
        affected_member_line_ids: Member line IDs affected by the override.
        original_candidate_references: Candidate references preserved for audit.
        downstream_taric_ntm_status: TARIC/NTM enrichment state after override.
    """

    group_id: str
    decision_type: DeclarationGroupTaricDecisionType = (
        DeclarationGroupTaricDecisionType.MANUAL_OVERRIDE
    )
    taric_code: str
    reviewer: str
    reason: str
    decided_at: datetime
    affected_member_line_ids: list[str]
    original_candidate_references: list[DeclarationGroupTaricOriginalCandidateReference] = Field(
        default_factory=list
    )
    downstream_taric_ntm_status: DeclarationGroupTaricDownstreamStatus = (
        DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    )

    @field_validator("group_id", "reviewer", "reason")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("manual override audit text fields must not be blank")
        return stripped

    @field_validator("taric_code")
    @classmethod
    def _validate_taric_code(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) != 10 or not stripped.isdigit():
            raise ValueError("manual override TARIC code must be exactly 10 digits")
        return stripped

    @field_validator("affected_member_line_ids")
    @classmethod
    def _member_line_ids_not_blank(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            line_id = value.strip()
            if not line_id:
                raise ValueError("affected member line IDs must not be blank")
            if line_id not in cleaned:
                cleaned.append(line_id)
        if not cleaned:
            raise ValueError("manual override must affect at least one member line")
        return cleaned


def build_declaration_group_taric_override(
    group: DeclarationLineReviewGroup,
    classification_workbenches: Sequence[DeclarationClassificationWorkbench],
    *,
    taric_code: str,
    reviewer: str,
    reason: str,
    decided_at: datetime,
) -> DeclarationGroupTaricManualOverride:
    """Build a manual TARIC override audit record for a review group.

    Args:
        group: Declaration line review group being overridden.
        classification_workbenches: Workbenches for the batch or group.
        taric_code: Manually entered 10-digit TARIC code.
        reviewer: Reviewer identity or role label.
        reason: Reviewer reason for entering a non-candidate TARIC code.
        decided_at: Caller-supplied timestamp for deterministic audit output.

    Returns:
        Manual override contract with affected line IDs, original candidates,
        and downstream TARIC/NTM status marked as not checked.

    Raises:
        ValueError: If group member workbenches are missing, or if Pydantic
            validation rejects the manual override contract fields.
    """

    workbench_by_line = _workbench_by_line_id(classification_workbenches)
    missing_line_ids = [
        line_id
        for line_id in group.line_ids
        if line_id not in workbench_by_line
    ]
    if missing_line_ids:
        raise ValueError(
            "group member workbenches are missing for line IDs: "
            + ", ".join(missing_line_ids)
        )

    return DeclarationGroupTaricManualOverride(
        group_id=group.group_id,
        taric_code=taric_code,
        reviewer=reviewer,
        reason=reason,
        decided_at=decided_at,
        affected_member_line_ids=list(group.line_ids),
        original_candidate_references=_original_candidate_references(
            group,
            workbench_by_line,
        ),
    )


def approve_declaration_group_candidate(
    group: DeclarationLineReviewGroup,
    classification_workbenches: Sequence[DeclarationClassificationWorkbench],
    *,
    selected_taric_code: str,
    reviewer: str,
    notes: str = "",
) -> list[DeclarationClassificationWorkbench]:
    """Approve a group candidate by delegating to line-level approval.

    Args:
        group: Declaration line review group whose member lines are approved.
        classification_workbenches: Workbenches for the batch or group.
        selected_taric_code: Reviewer-selected group candidate TARIC code.
        reviewer: Reviewer identity or role label.
        notes: Optional reviewer notes copied to each member approval.

    Returns:
        Workbenches in the same order as supplied, with group member
        workbenches replaced by their delegated approval results.

    Raises:
        ValueError: If any group member has no workbench, or if the selected
            code is rejected by existing line-level candidate validation.
    """

    member_line_ids = set(group.line_ids)
    workbench_line_ids = {workbench.line_id for workbench in classification_workbenches}
    missing_line_ids = [
        line_id
        for line_id in group.line_ids
        if line_id not in workbench_line_ids
    ]
    if missing_line_ids:
        raise ValueError(
            "group member workbenches are missing for line IDs: "
            + ", ".join(missing_line_ids)
        )

    updated_workbenches: list[DeclarationClassificationWorkbench] = []
    for workbench in classification_workbenches:
        if workbench.line_id not in member_line_ids:
            updated_workbenches.append(workbench)
            continue
        updated_workbenches.append(
            approve_declaration_classification(
                workbench,
                selected_taric_code=selected_taric_code,
                reviewer=reviewer,
                notes=notes,
            )
        )
    return updated_workbenches


def build_group_taric_enrichment_statuses(
    groups: Sequence[DeclarationLineReviewGroup],
    enrichments: Sequence[DeclarationTaricEnrichment],
) -> list[DeclarationGroupTaricEnrichmentStatus]:
    """Build deterministic group TARIC/NTM enrichment status summaries.

    Args:
        groups: Declaration line review groups to summarize.
        enrichments: Line-level TARIC/NTM enrichments keyed by line ID.

    Returns:
        Group TARIC/NTM status summaries sorted deterministically by group key.
    """

    enrichment_by_line = _enrichment_by_line_id(enrichments)
    return [
        _build_group_taric_enrichment_status(group, enrichment_by_line)
        for group in sorted(groups, key=_group_sort_key)
    ]


def _workbench_by_line_id(
    workbenches: Sequence[DeclarationClassificationWorkbench],
) -> dict[str, DeclarationClassificationWorkbench]:
    by_line: dict[str, DeclarationClassificationWorkbench] = {}
    for workbench in workbenches:
        by_line.setdefault(workbench.line_id, workbench)
    return by_line


def _original_candidate_references(
    group: DeclarationLineReviewGroup,
    workbench_by_line: dict[str, DeclarationClassificationWorkbench],
) -> list[DeclarationGroupTaricOriginalCandidateReference]:
    references: list[DeclarationGroupTaricOriginalCandidateReference] = []
    for line_id in group.line_ids:
        workbench = workbench_by_line[line_id]
        for candidate in sorted(workbench.candidates, key=_candidate_sort_key):
            references.append(
                DeclarationGroupTaricOriginalCandidateReference(
                    line_id=line_id,
                    candidate_rank=candidate.rank,
                    taric_code=candidate.taric_code,
                    source=candidate.source,
                    description=candidate.description,
                    reasoning=candidate.reasoning,
                    selected=_candidate_was_selected(candidate, workbench),
                )
            )
    return references


def _build_group_taric_enrichment_status(
    group: DeclarationLineReviewGroup,
    enrichment_by_line: dict[str, DeclarationTaricEnrichment],
) -> DeclarationGroupTaricEnrichmentStatus:
    line_enrichments: list[DeclarationTaricEnrichment] = []
    missing_line_ids: list[str] = []
    for line_id in group.line_ids:
        enrichment = enrichment_by_line.get(line_id)
        if enrichment is None:
            missing_line_ids.append(line_id)
            continue
        line_enrichments.append(enrichment)

    measure_risks = [
        risk
        for enrichment in line_enrichments
        for risk in enrichment.measure_risks
    ]
    review_actions = [
        action
        for enrichment in line_enrichments
        for action in enrichment.review_actions
    ]
    status = _group_taric_enrichment_status(
        missing_line_ids=missing_line_ids,
        enrichments=line_enrichments,
        measure_risks=measure_risks,
        review_actions=review_actions,
    )
    return DeclarationGroupTaricEnrichmentStatus(
        group_id=group.group_id,
        member_line_ids=list(group.line_ids),
        status=status,
        review_required=status is not DeclarationGroupTaricDownstreamStatus.CHECKED_NO_ISSUES,
        missing_line_ids=missing_line_ids,
        line_enrichments=line_enrichments,
        measure_risks=measure_risks,
        additional_codes=[
            additional_code
            for enrichment in line_enrichments
            for additional_code in enrichment.additional_codes
        ],
        preferential_opportunities=[
            opportunity
            for enrichment in line_enrichments
            for opportunity in enrichment.preferential_opportunities
        ],
        review_actions=review_actions,
        blocking_action_count=sum(1 for action in review_actions if action.blocking),
        regulatory_summaries=[
            enrichment.regulatory_summary
            for enrichment in line_enrichments
            if enrichment.regulatory_summary
        ],
        review_reasons=_group_taric_enrichment_review_reasons(
            missing_line_ids=missing_line_ids,
            measure_risks=measure_risks,
            review_actions=review_actions,
        ),
    )


def _group_taric_enrichment_status(
    *,
    missing_line_ids: list[str],
    enrichments: list[DeclarationTaricEnrichment],
    measure_risks: list[TaricMeasureRisk],
    review_actions: list[DeclarationTaricReviewAction],
) -> DeclarationGroupTaricDownstreamStatus:
    if missing_line_ids or not enrichments:
        return DeclarationGroupTaricDownstreamStatus.NOT_CHECKED
    if _has_blocking_taric_action(enrichments, review_actions) or any(
        risk.severity == "blocked" for risk in measure_risks
    ):
        return DeclarationGroupTaricDownstreamStatus.BLOCKED
    if review_actions or any(_is_material_taric_risk(risk) for risk in measure_risks):
        return DeclarationGroupTaricDownstreamStatus.NEEDS_REVIEW
    return DeclarationGroupTaricDownstreamStatus.CHECKED_NO_ISSUES


def _group_taric_enrichment_review_reasons(
    *,
    missing_line_ids: list[str],
    measure_risks: list[TaricMeasureRisk],
    review_actions: list[DeclarationTaricReviewAction],
) -> list[str]:
    reasons: list[str] = []
    if missing_line_ids:
        reasons.append(
            "TARIC/NTM enrichment is missing for line IDs: "
            f"{', '.join(missing_line_ids)}."
        )
    if any(action.blocking for action in review_actions):
        reasons.append("Blocking TARIC/NTM review action is present.")
    if any(risk.severity == "blocked" for risk in measure_risks):
        reasons.append("Blocked TARIC/NTM measure risk is present.")
    if any(action for action in review_actions if not action.blocking):
        reasons.append("TARIC/NTM review action is present.")
    if any(_is_material_taric_risk(risk) for risk in measure_risks):
        reasons.append("Material TARIC/NTM measure risk is present.")
    return _dedupe_strings(reasons)


def _enrichment_by_line_id(
    enrichments: Sequence[DeclarationTaricEnrichment],
) -> dict[str, DeclarationTaricEnrichment]:
    by_line: dict[str, DeclarationTaricEnrichment] = {}
    for enrichment in enrichments:
        by_line.setdefault(enrichment.line_id, enrichment)
    return by_line


def _has_blocking_taric_action(
    enrichments: list[DeclarationTaricEnrichment],
    review_actions: list[DeclarationTaricReviewAction],
) -> bool:
    return any(action.blocking for action in review_actions) or any(
        enrichment.blocking_action_count > 0 for enrichment in enrichments
    )


def _is_material_taric_risk(risk: TaricMeasureRisk) -> bool:
    return risk.severity not in {"info", "not_applicable"}


_GROUP_CODE_SOURCE_ORDER = {
    DeclarationLineGroupingCodeSource.SELECTED_TARIC: 0,
    DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE: 1,
    DeclarationLineGroupingCodeSource.NO_CODE: 2,
}


def _group_sort_key(group: DeclarationLineReviewGroup) -> tuple[int, str, str, str]:
    return (
        _GROUP_CODE_SOURCE_ORDER[group.grouping_code_source],
        group.grouping_code or "",
        group.normalized_description_family,
        group.group_id,
    )


def _candidate_sort_key(candidate: DeclarationClassificationCandidate) -> tuple[int, str, str]:
    return (candidate.rank, _digits(candidate.taric_code), candidate.taric_code)


def _candidate_was_selected(
    candidate: DeclarationClassificationCandidate,
    workbench: DeclarationClassificationWorkbench,
) -> bool:
    decision_code = _digits(workbench.decision.selected_taric_code or "")
    candidate_code = _digits(candidate.taric_code)
    if decision_code:
        return candidate_code == decision_code
    return candidate.selected


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def _dedupe_strings(values: list[str]) -> list[str]:
    deduped: list[str] = []
    for value in values:
        if value and value not in deduped:
            deduped.append(value)
    return deduped
