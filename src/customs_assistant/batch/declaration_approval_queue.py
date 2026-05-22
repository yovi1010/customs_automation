"""Declaration approval queue contracts for reviewer signoff gates."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessField,
    DeclarationCompletenessResolution,
    DeclarationCompletenessStatus,
)
from customs_assistant.core.approval import (
    ApprovalRecord,
    ApprovalState,
    ApprovalTargetType,
    ReviewerRole,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


class DeclarationApprovalQueueLane(StrEnum):
    """Reviewer queue lanes for declaration approval readiness."""

    PREPARED = "prepared"
    NEEDS_INFO = "needs_info"
    BLOCKED = "blocked"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    READY_FOR_EXPORT = "ready_for_export"


class DeclarationApprovalSignoffArea(StrEnum):
    """Signoff area required before declaration export readiness."""

    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TARIC_MEASURES = "taric_measures"
    WAIVERS = "waivers"
    FINAL_READINESS = "final_readiness"


class DeclarationApprovalSignoffStatus(StrEnum):
    """Current status for a required reviewer signoff."""

    PENDING = "pending"
    NEEDS_INFO = "needs_info"
    BLOCKED = "blocked"
    SIGNED_OFF = "signed_off"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class DeclarationApprovalSignoffRequirement(BaseModel):
    """Reviewer signoff required for a declaration approval gate.

    Args:
        requirement_id: Stable requirement identifier.
        area: Business area requiring signoff.
        target_id: Declaration, line, or waiver identifier being reviewed.
        target_type: Approval target family used by approval records.
        reviewer_role: Reviewer role expected to sign off the requirement.
        label: Reviewer-facing requirement label.
        status: Current signoff status.
        blocker_keys: Completeness field keys currently blocking the signoff.
        evidence_refs: Evidence references attached to related completeness fields.
        reason: Reviewer-facing explanation of the current status.
    """

    requirement_id: str
    area: DeclarationApprovalSignoffArea
    target_id: str
    target_type: ApprovalTargetType
    reviewer_role: ReviewerRole
    label: str
    status: DeclarationApprovalSignoffStatus = DeclarationApprovalSignoffStatus.PENDING
    blocker_keys: tuple[str, ...] = Field(default_factory=tuple)
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)
    reason: str = ""

    @field_validator("requirement_id", "target_id", "label")
    @classmethod
    def _required_text_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("approval queue requirement text fields must not be blank")
        return stripped

    @field_validator("blocker_keys", "evidence_refs")
    @classmethod
    def _dedupe_text_tuple(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _dedupe(values)


class DeclarationApprovalQueueItem(BaseModel):
    """One declaration summarized for reviewer approval queues.

    Args:
        shipment_id: Stable declaration or shipment identifier.
        primary_lane: Highest-priority queue lane for the declaration.
        lanes: All queue lanes the declaration belongs to.
        line_ids: Declaration lines covered by the item.
        signoff_requirements: Required reviewer signoffs.
        missing_signoff_count: Count of signoffs not yet satisfied.
        blocker_count: Count of completeness blockers and blocked signoffs.
        follow_up_questions: Deduplicated follow-up questions for reviewers.
        summary: Compact reviewer-facing status summary.
    """

    shipment_id: str
    primary_lane: DeclarationApprovalQueueLane
    lanes: tuple[DeclarationApprovalQueueLane, ...]
    line_ids: tuple[str, ...] = Field(default_factory=tuple)
    signoff_requirements: tuple[DeclarationApprovalSignoffRequirement, ...] = Field(
        default_factory=tuple
    )
    missing_signoff_count: int = 0
    blocker_count: int = 0
    follow_up_questions: tuple[str, ...] = Field(default_factory=tuple)
    summary: str = ""

    @field_validator("shipment_id")
    @classmethod
    def _shipment_id_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("shipment_id must not be blank")
        return stripped


class DeclarationApprovalQueueBucket(BaseModel):
    """Declarations grouped into one reviewer queue lane.

    Args:
        lane: Queue lane represented by this bucket.
        items: Queue items assigned to the lane.
    """

    lane: DeclarationApprovalQueueLane
    items: tuple[DeclarationApprovalQueueItem, ...] = Field(default_factory=tuple)


class DeclarationApprovalQueue(BaseModel):
    """Reviewer approval queue for declaration readiness.

    Args:
        items: Queue items in input order.
        buckets: Queue items grouped by lane.
        ready_for_export_count: Number of declarations ready for export handoff.
        blocked_count: Number of declarations in the blocked lane.
        missing_signoff_count: Total unsatisfied signoff requirements.
    """

    items: tuple[DeclarationApprovalQueueItem, ...] = Field(default_factory=tuple)
    buckets: tuple[DeclarationApprovalQueueBucket, ...] = Field(default_factory=tuple)
    ready_for_export_count: int = 0
    blocked_count: int = 0
    missing_signoff_count: int = 0

    def bucket(self, lane: DeclarationApprovalQueueLane) -> DeclarationApprovalQueueBucket:
        """Return a queue bucket by lane.

        Args:
            lane: Queue lane to retrieve.

        Returns:
            Matching queue bucket, or an empty bucket if absent.

        Raises:
            None.
        """

        for bucket in self.buckets:
            if bucket.lane is lane:
                return bucket
        return DeclarationApprovalQueueBucket(lane=lane)


def build_declaration_approval_queue(
    resolutions: list[DeclarationCompletenessResolution],
    *,
    approval_records: list[ApprovalRecord] | None = None,
) -> DeclarationApprovalQueue:
    """Build reviewer queue lanes from declaration completeness and approvals.

    Args:
        resolutions: Declaration completeness resolutions to queue.
        approval_records: Approval records carrying specialist, waiver, and
            final readiness signoffs.

    Returns:
        Typed approval queue with one bucket per SPR-059 lane.

    Raises:
        pydantic.ValidationError: If derived queue contracts are invalid.
    """

    index = _ApprovalRecordIndex(approval_records or [])
    items = tuple(_queue_item(resolution, index) for resolution in resolutions)
    buckets = tuple(
        DeclarationApprovalQueueBucket(
            lane=lane,
            items=tuple(item for item in items if lane in item.lanes),
        )
        for lane in DeclarationApprovalQueueLane
    )
    return DeclarationApprovalQueue(
        items=items,
        buckets=buckets,
        ready_for_export_count=len(
            [item for item in items if DeclarationApprovalQueueLane.READY_FOR_EXPORT in item.lanes]
        ),
        blocked_count=len([item for item in items if DeclarationApprovalQueueLane.BLOCKED in item.lanes]),
        missing_signoff_count=sum(item.missing_signoff_count for item in items),
    )


class _ApprovalRecordIndex:
    """Internal lookup for approval records by target type and identifier."""

    def __init__(self, records: list[ApprovalRecord]) -> None:
        self._by_type_and_id: dict[tuple[ApprovalTargetType, str], ApprovalRecord] = {
            (record.target_type, record.target_id): record for record in records
        }
        self._by_target_id: dict[str, list[ApprovalRecord]] = {}
        for record in records:
            self._by_target_id.setdefault(record.target_id, []).append(record)

    def find(
        self,
        target_id: str,
        target_type: ApprovalTargetType,
    ) -> ApprovalRecord | None:
        """Return the best approval record for a target."""

        exact = self._by_type_and_id.get((target_type, target_id))
        if exact is not None:
            return exact
        for record in self._by_target_id.get(target_id, []):
            if record.target_type in {ApprovalTargetType.DECLARATION_LINE, target_type}:
                return record
        return None


def _queue_item(
    resolution: DeclarationCompletenessResolution,
    index: _ApprovalRecordIndex,
) -> DeclarationApprovalQueueItem:
    final_record = index.find(resolution.shipment_id, ApprovalTargetType.DECLARATION)
    requirements = tuple(_signoff_requirements(resolution, index, final_record))
    missing_count = sum(1 for requirement in requirements if not _requirement_satisfied(requirement))
    blocker_count = _blocker_count(resolution, requirements)
    lanes = _lanes(resolution, requirements, final_record)
    primary_lane = _primary_lane(lanes)
    return DeclarationApprovalQueueItem(
        shipment_id=resolution.shipment_id,
        primary_lane=primary_lane,
        lanes=lanes,
        line_ids=tuple(line.line_id for line in resolution.lines),
        signoff_requirements=requirements,
        missing_signoff_count=missing_count,
        blocker_count=blocker_count,
        follow_up_questions=tuple(resolution.follow_up_questions),
        summary=_summary(resolution, requirements, lanes),
    )


def _signoff_requirements(
    resolution: DeclarationCompletenessResolution,
    index: _ApprovalRecordIndex,
    final_record: ApprovalRecord | None,
) -> list[DeclarationApprovalSignoffRequirement]:
    requirements: list[DeclarationApprovalSignoffRequirement] = []
    for line in resolution.lines:
        line_fields = [field for field in line.fields if field.line_id == line.line_id]
        requirements.extend(
            [
                _domain_requirement(
                    area=DeclarationApprovalSignoffArea.CLASSIFICATION,
                    target_type=ApprovalTargetType.CLASSIFICATION,
                    role=ReviewerRole.CLASSIFICATION_REVIEWER,
                    line_id=line.line_id,
                    label=f"Classification signoff for line {line.line_id}",
                    fields=_fields_for_source(line_fields, "classification"),
                    record=index.find(line.line_id, ApprovalTargetType.CLASSIFICATION),
                ),
                _domain_requirement(
                    area=DeclarationApprovalSignoffArea.ORIGIN,
                    target_type=ApprovalTargetType.ORIGIN,
                    role=ReviewerRole.ORIGIN_REVIEWER,
                    line_id=line.line_id,
                    label=f"Origin signoff for line {line.line_id}",
                    fields=_fields_for_source(line_fields, "origin"),
                    record=index.find(line.line_id, ApprovalTargetType.ORIGIN),
                ),
                _domain_requirement(
                    area=DeclarationApprovalSignoffArea.VALUATION,
                    target_type=ApprovalTargetType.VALUATION,
                    role=ReviewerRole.VALUATION_REVIEWER,
                    line_id=line.line_id,
                    label=f"Valuation signoff for line {line.line_id}",
                    fields=_fields_for_source(line_fields, "valuation"),
                    record=index.find(line.line_id, ApprovalTargetType.VALUATION),
                ),
                _domain_requirement(
                    area=DeclarationApprovalSignoffArea.TARIC_MEASURES,
                    target_type=ApprovalTargetType.TARIC_MEASURE,
                    role=ReviewerRole.REGULATORY_REVIEWER,
                    line_id=line.line_id,
                    label=f"TARIC measures signoff for line {line.line_id}",
                    fields=_fields_for_source(line_fields, "taric"),
                    record=index.find(line.line_id, ApprovalTargetType.TARIC_MEASURE),
                ),
            ]
        )

    requirements.extend(_waiver_requirements(resolution, index))
    requirements.append(_final_readiness_requirement(resolution, final_record))
    return requirements


def _domain_requirement(
    *,
    area: DeclarationApprovalSignoffArea,
    target_type: ApprovalTargetType,
    role: ReviewerRole,
    line_id: str,
    label: str,
    fields: list[DeclarationCompletenessField],
    record: ApprovalRecord | None,
) -> DeclarationApprovalSignoffRequirement:
    field_status = _status_from_fields(fields)
    record_status = _status_from_record(record, role)
    status = _combine_statuses(field_status, record_status)
    return DeclarationApprovalSignoffRequirement(
        requirement_id=f"{line_id}:{area.value}",
        area=area,
        target_id=line_id,
        target_type=target_type,
        reviewer_role=role,
        label=label,
        status=status,
        blocker_keys=_blocking_field_keys(fields),
        evidence_refs=_field_evidence_refs(fields),
        reason=_requirement_reason(fields, record, status),
    )


def _waiver_requirements(
    resolution: DeclarationCompletenessResolution,
    index: _ApprovalRecordIndex,
) -> list[DeclarationApprovalSignoffRequirement]:
    waiver_fields = [
        field
        for field in _all_fields(resolution)
        if field.status is DeclarationCompletenessStatus.WAIVED and field.waiver is not None
    ]
    requirements: list[DeclarationApprovalSignoffRequirement] = []
    for field in waiver_fields:
        waiver = field.waiver
        if waiver is None:
            continue
        record = index.find(waiver.waiver_id, ApprovalTargetType.OTHER)
        status = (
            DeclarationApprovalSignoffStatus.SIGNED_OFF
            if waiver.reviewer or _record_has_role_decision(record, ReviewerRole.COMPLIANCE_MANAGER)
            else DeclarationApprovalSignoffStatus.PENDING
        )
        record_status = _status_from_record(record, ReviewerRole.COMPLIANCE_MANAGER)
        status = _combine_statuses(status, record_status)
        requirements.append(
            DeclarationApprovalSignoffRequirement(
                requirement_id=f"waiver:{waiver.waiver_id}",
                area=DeclarationApprovalSignoffArea.WAIVERS,
                target_id=waiver.waiver_id,
                target_type=ApprovalTargetType.OTHER,
                reviewer_role=ReviewerRole.COMPLIANCE_MANAGER,
                label=f"Waiver signoff for {field.label}",
                status=status,
                blocker_keys=(field.field_key,),
                evidence_refs=tuple(field.evidence_refs),
                reason=waiver.reason,
            )
        )
    return requirements


def _final_readiness_requirement(
    resolution: DeclarationCompletenessResolution,
    record: ApprovalRecord | None,
) -> DeclarationApprovalSignoffRequirement:
    field_status = (
        DeclarationApprovalSignoffStatus.PENDING
        if resolution.can_approve
        else _status_from_fields(list(_all_fields(resolution)))
    )
    record_status = _final_record_status(record)
    status = _combine_statuses(field_status, record_status)
    return DeclarationApprovalSignoffRequirement(
        requirement_id=f"{resolution.shipment_id}:final_readiness",
        area=DeclarationApprovalSignoffArea.FINAL_READINESS,
        target_id=resolution.shipment_id,
        target_type=ApprovalTargetType.DECLARATION,
        reviewer_role=ReviewerRole.DECLARATION_APPROVER,
        label="Final declaration readiness signoff",
        status=status,
        blocker_keys=tuple(field.field_key for field in resolution.blockers),
        evidence_refs=_field_evidence_refs(list(_all_fields(resolution))),
        reason=_final_readiness_reason(resolution, record, status),
    )


def _status_from_fields(
    fields: list[DeclarationCompletenessField],
) -> DeclarationApprovalSignoffStatus:
    blocking_fields = [field for field in fields if field.blocking]
    if not blocking_fields:
        return DeclarationApprovalSignoffStatus.PENDING
    if any(field.status is DeclarationCompletenessStatus.CONFLICTING for field in blocking_fields):
        return DeclarationApprovalSignoffStatus.BLOCKED
    if any(field.status is DeclarationCompletenessStatus.BLOCKED for field in blocking_fields):
        return DeclarationApprovalSignoffStatus.BLOCKED
    return DeclarationApprovalSignoffStatus.NEEDS_INFO


def _status_from_record(
    record: ApprovalRecord | None,
    role: ReviewerRole,
) -> DeclarationApprovalSignoffStatus:
    if record is None:
        return DeclarationApprovalSignoffStatus.PENDING
    if record.current_state is ApprovalState.SUPERSEDED:
        return DeclarationApprovalSignoffStatus.SUPERSEDED
    if _record_has_rejection(record):
        return DeclarationApprovalSignoffStatus.REJECTED
    if record.current_state is ApprovalState.BLOCKED:
        return DeclarationApprovalSignoffStatus.BLOCKED
    if _record_has_role_decision(record, role):
        return DeclarationApprovalSignoffStatus.SIGNED_OFF
    return DeclarationApprovalSignoffStatus.PENDING


def _final_record_status(record: ApprovalRecord | None) -> DeclarationApprovalSignoffStatus:
    if record is None:
        return DeclarationApprovalSignoffStatus.PENDING
    if record.current_state is ApprovalState.SUPERSEDED:
        return DeclarationApprovalSignoffStatus.SUPERSEDED
    if _record_has_rejection(record):
        return DeclarationApprovalSignoffStatus.REJECTED
    if record.current_state is ApprovalState.BLOCKED:
        return DeclarationApprovalSignoffStatus.BLOCKED
    if record.current_state in {ApprovalState.APPROVED, ApprovalState.FILED}:
        return DeclarationApprovalSignoffStatus.SIGNED_OFF
    return DeclarationApprovalSignoffStatus.PENDING


def _combine_statuses(
    field_status: DeclarationApprovalSignoffStatus,
    record_status: DeclarationApprovalSignoffStatus,
) -> DeclarationApprovalSignoffStatus:
    priority = (
        DeclarationApprovalSignoffStatus.SUPERSEDED,
        DeclarationApprovalSignoffStatus.REJECTED,
        DeclarationApprovalSignoffStatus.BLOCKED,
        DeclarationApprovalSignoffStatus.NEEDS_INFO,
        DeclarationApprovalSignoffStatus.SIGNED_OFF,
        DeclarationApprovalSignoffStatus.PENDING,
    )
    for status in priority:
        if field_status is status or record_status is status:
            return status
    return DeclarationApprovalSignoffStatus.PENDING


def _lanes(
    resolution: DeclarationCompletenessResolution,
    requirements: tuple[DeclarationApprovalSignoffRequirement, ...],
    final_record: ApprovalRecord | None,
) -> tuple[DeclarationApprovalQueueLane, ...]:
    lanes: list[DeclarationApprovalQueueLane] = []
    statuses = {requirement.status for requirement in requirements}
    if DeclarationApprovalSignoffStatus.SUPERSEDED in statuses:
        lanes.append(DeclarationApprovalQueueLane.SUPERSEDED)
    if DeclarationApprovalSignoffStatus.REJECTED in statuses:
        lanes.append(DeclarationApprovalQueueLane.REJECTED)
    if DeclarationApprovalSignoffStatus.BLOCKED in statuses:
        lanes.append(DeclarationApprovalQueueLane.BLOCKED)
    if resolution.blockers or DeclarationApprovalSignoffStatus.NEEDS_INFO in statuses:
        lanes.append(DeclarationApprovalQueueLane.NEEDS_INFO)
    if final_record is not None and final_record.current_state in {
        ApprovalState.APPROVED,
        ApprovalState.FILED,
    }:
        lanes.append(DeclarationApprovalQueueLane.APPROVED)
    if resolution.can_approve and all(_requirement_satisfied(requirement) for requirement in requirements):
        lanes.append(DeclarationApprovalQueueLane.READY_FOR_EXPORT)
    if not lanes:
        lanes.append(DeclarationApprovalQueueLane.PREPARED)
    return tuple(dict.fromkeys(lanes))


def _primary_lane(
    lanes: tuple[DeclarationApprovalQueueLane, ...],
) -> DeclarationApprovalQueueLane:
    priority = (
        DeclarationApprovalQueueLane.SUPERSEDED,
        DeclarationApprovalQueueLane.REJECTED,
        DeclarationApprovalQueueLane.BLOCKED,
        DeclarationApprovalQueueLane.NEEDS_INFO,
        DeclarationApprovalQueueLane.READY_FOR_EXPORT,
        DeclarationApprovalQueueLane.APPROVED,
        DeclarationApprovalQueueLane.PREPARED,
    )
    for lane in priority:
        if lane in lanes:
            return lane
    return DeclarationApprovalQueueLane.PREPARED


def _requirement_satisfied(requirement: DeclarationApprovalSignoffRequirement) -> bool:
    return requirement.status is DeclarationApprovalSignoffStatus.SIGNED_OFF


def _blocker_count(
    resolution: DeclarationCompletenessResolution,
    requirements: tuple[DeclarationApprovalSignoffRequirement, ...],
) -> int:
    signoff_blockers = sum(
        1
        for requirement in requirements
        if requirement.status
        in {
            DeclarationApprovalSignoffStatus.BLOCKED,
            DeclarationApprovalSignoffStatus.REJECTED,
            DeclarationApprovalSignoffStatus.SUPERSEDED,
        }
    )
    return len(resolution.blockers) + signoff_blockers


def _fields_for_source(
    fields: list[DeclarationCompletenessField],
    source: str,
) -> list[DeclarationCompletenessField]:
    return [
        field
        for field in fields
        if field.source == source or field.field_key.startswith(f"{source}.")
    ]


def _all_fields(
    resolution: DeclarationCompletenessResolution,
) -> Iterable[DeclarationCompletenessField]:
    yield from resolution.shipment_fields
    for line in resolution.lines:
        yield from line.fields


def _blocking_field_keys(fields: list[DeclarationCompletenessField]) -> tuple[str, ...]:
    return tuple(field.field_key for field in fields if field.blocking)


def _field_evidence_refs(fields: list[DeclarationCompletenessField]) -> tuple[str, ...]:
    return _dedupe(ref for field in fields for ref in field.evidence_refs)


def _requirement_reason(
    fields: list[DeclarationCompletenessField],
    record: ApprovalRecord | None,
    status: DeclarationApprovalSignoffStatus,
) -> str:
    if record is not None and record.blocking_reasons():
        return "; ".join(record.blocking_reasons())
    blocking_reasons = [field.reason for field in fields if field.blocking and field.reason]
    if blocking_reasons:
        return "; ".join(_dedupe(blocking_reasons))
    if status is DeclarationApprovalSignoffStatus.SIGNED_OFF:
        return "Reviewer signoff recorded."
    return "Reviewer signoff is required."


def _final_readiness_reason(
    resolution: DeclarationCompletenessResolution,
    record: ApprovalRecord | None,
    status: DeclarationApprovalSignoffStatus,
) -> str:
    if record is not None and record.blocking_reasons():
        return "; ".join(record.blocking_reasons())
    if resolution.blockers:
        return "Declaration has unresolved completeness blockers."
    if status is DeclarationApprovalSignoffStatus.SIGNED_OFF:
        return "Final declaration readiness approved."
    return "Final declaration readiness signoff is required."


def _record_has_role_decision(record: ApprovalRecord | None, role: ReviewerRole) -> bool:
    if record is None:
        return False
    return any(
        decision.actor.role is role
        and decision.state
        in {
            ApprovalState.REVIEWED,
            ApprovalState.APPROVED,
            ApprovalState.FILED,
        }
        for decision in record.decisions
    )


def _record_has_rejection(record: ApprovalRecord) -> bool:
    rejection_tokens = ("reject", "rejected", "not_approved", "do_not_file")
    for decision in record.decisions:
        text = " ".join([decision.reason, decision.notes, *decision.blocker_codes]).casefold()
        if any(token in text for token in rejection_tokens):
            return True
    return False


def _summary(
    resolution: DeclarationCompletenessResolution,
    requirements: tuple[DeclarationApprovalSignoffRequirement, ...],
    lanes: tuple[DeclarationApprovalQueueLane, ...],
) -> str:
    if DeclarationApprovalQueueLane.READY_FOR_EXPORT in lanes:
        return "Declaration is approved and ready for export handoff."
    missing = sum(1 for requirement in requirements if not _requirement_satisfied(requirement))
    if resolution.blockers:
        return f"Declaration has {len(resolution.blockers)} blocker(s) and {missing} missing signoff(s)."
    if missing:
        return f"Declaration is prepared with {missing} missing reviewer signoff(s)."
    return "Declaration approval queue item is prepared."


def _dedupe(values: Iterable[str]) -> tuple[str, ...]:
    results: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        results.append(text)
    return tuple(results)
