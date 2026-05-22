"""Tests for SPR-059 declaration approval reviewer queues."""

from __future__ import annotations

from customs_assistant.batch.declaration_approval_queue import (
    DeclarationApprovalQueueLane,
    DeclarationApprovalSignoffArea,
    DeclarationApprovalSignoffStatus,
    build_declaration_approval_queue,
)
from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessField,
    DeclarationCompletenessLineResult,
    DeclarationCompletenessResolution,
    DeclarationCompletenessScope,
    DeclarationCompletenessStatus,
    DeclarationCompletenessWaiver,
)
from customs_assistant.core.approval import (
    ApprovalActor,
    ApprovalDecision,
    ApprovalRecord,
    ApprovalState,
    ApprovalTargetType,
    ReviewerRole,
)


def _complete_field(
    source: str,
    role: ReviewerRole,
    *,
    field_key: str | None = None,
    line_id: str = "line-001",
) -> DeclarationCompletenessField:
    return DeclarationCompletenessField(
        field_key=field_key or f"{source}.approval",
        label=f"{source.title()} approval",
        scope=DeclarationCompletenessScope.LINE,
        responsible_role=role,
        status=DeclarationCompletenessStatus.COMPLETE,
        line_id=line_id,
        reason="Complete.",
        source=source,
    )


def _missing_field(
    source: str,
    role: ReviewerRole,
    *,
    status: DeclarationCompletenessStatus = DeclarationCompletenessStatus.MISSING,
    line_id: str = "line-001",
) -> DeclarationCompletenessField:
    return DeclarationCompletenessField(
        field_key=f"{source}.evidence",
        label=f"{source.title()} evidence",
        scope=DeclarationCompletenessScope.LINE,
        responsible_role=role,
        status=status,
        line_id=line_id,
        reason=f"{source.title()} evidence is missing.",
        follow_up_question=f"Provide {source} evidence.",
        source=source,
        blocking=True,
    )


def _resolution(
    shipment_id: str = "decl-001",
    *,
    extra_fields: list[DeclarationCompletenessField] | None = None,
    can_approve: bool = True,
) -> DeclarationCompletenessResolution:
    fields = [
        _complete_field("classification", ReviewerRole.CLASSIFICATION_REVIEWER),
        _complete_field("origin", ReviewerRole.ORIGIN_REVIEWER),
        _complete_field("valuation", ReviewerRole.VALUATION_REVIEWER),
        _complete_field("taric", ReviewerRole.REGULATORY_REVIEWER, field_key="taric.enrichment"),
        *(extra_fields or []),
    ]
    blockers = [field for field in fields if field.blocking]
    return DeclarationCompletenessResolution(
        shipment_id=shipment_id,
        lines=[
            DeclarationCompletenessLineResult(
                line_id="line-001",
                description="Widget assembly",
                fields=fields,
                can_approve=not blockers,
                follow_up_questions=[
                    field.follow_up_question
                    for field in blockers
                    if field.follow_up_question is not None
                ],
            )
        ],
        blockers=blockers,
        follow_up_questions=[
            field.follow_up_question for field in blockers if field.follow_up_question is not None
        ],
        can_approve=can_approve and not blockers,
        summary="Declaration completeness passed.",
    )


def _actor(role: ReviewerRole) -> ApprovalActor:
    return ApprovalActor(actor_id=f"actor:{role.value}", role=role)


def _decision(
    target_id: str,
    target_type: ApprovalTargetType,
    state: ApprovalState,
    role: ReviewerRole,
    *,
    decision_id: str,
    reason: str = "",
    superseded_by_decision_id: str | None = None,
) -> ApprovalDecision:
    return ApprovalDecision(
        decision_id=decision_id,
        target_id=target_id,
        target_type=target_type,
        state=state,
        actor=_actor(role),
        reason=reason,
        superseded_by_decision_id=superseded_by_decision_id,
    )


def _review_record(
    target_type: ApprovalTargetType,
    role: ReviewerRole,
    *,
    target_id: str = "line-001",
) -> ApprovalRecord:
    record = ApprovalRecord(target_id=target_id, target_type=target_type)
    return record.with_decision(
        _decision(
            target_id,
            target_type,
            ApprovalState.REVIEWED,
            role,
            decision_id=f"review:{target_type.value}:{target_id}",
        )
    )


def _final_approval_record(shipment_id: str = "decl-001") -> ApprovalRecord:
    record = ApprovalRecord(target_id=shipment_id, target_type=ApprovalTargetType.DECLARATION)
    record = record.with_decision(
        _decision(
            shipment_id,
            ApprovalTargetType.DECLARATION,
            ApprovalState.REVIEWED,
            ReviewerRole.COMPLIANCE_MANAGER,
            decision_id=f"review:final:{shipment_id}",
        )
    )
    return record.with_decision(
        _decision(
            shipment_id,
            ApprovalTargetType.DECLARATION,
            ApprovalState.APPROVED,
            ReviewerRole.DECLARATION_APPROVER,
            decision_id=f"approve:final:{shipment_id}",
        )
    )


def test_prepared_queue_requires_all_domain_and_final_signoffs() -> None:
    """Complete declaration facts still wait for explicit reviewer signoffs."""

    queue = build_declaration_approval_queue([_resolution()])
    item = queue.items[0]

    assert item.primary_lane is DeclarationApprovalQueueLane.PREPARED
    assert item.missing_signoff_count == 5
    assert {requirement.area for requirement in item.signoff_requirements} == {
        DeclarationApprovalSignoffArea.CLASSIFICATION,
        DeclarationApprovalSignoffArea.ORIGIN,
        DeclarationApprovalSignoffArea.VALUATION,
        DeclarationApprovalSignoffArea.TARIC_MEASURES,
        DeclarationApprovalSignoffArea.FINAL_READINESS,
    }
    assert all(
        requirement.status is DeclarationApprovalSignoffStatus.PENDING
        for requirement in item.signoff_requirements
    )


def test_ready_for_export_requires_specialist_and_final_approval_records() -> None:
    """Specialist reviews plus final approval place a declaration in export readiness."""

    queue = build_declaration_approval_queue(
        [_resolution()],
        approval_records=[
            _review_record(ApprovalTargetType.CLASSIFICATION, ReviewerRole.CLASSIFICATION_REVIEWER),
            _review_record(ApprovalTargetType.ORIGIN, ReviewerRole.ORIGIN_REVIEWER),
            _review_record(ApprovalTargetType.VALUATION, ReviewerRole.VALUATION_REVIEWER),
            _review_record(ApprovalTargetType.TARIC_MEASURE, ReviewerRole.REGULATORY_REVIEWER),
            _final_approval_record(),
        ],
    )
    item = queue.items[0]

    assert item.primary_lane is DeclarationApprovalQueueLane.READY_FOR_EXPORT
    assert DeclarationApprovalQueueLane.APPROVED in item.lanes
    assert item.missing_signoff_count == 0
    assert queue.ready_for_export_count == 1
    assert len(queue.bucket(DeclarationApprovalQueueLane.READY_FOR_EXPORT).items) == 1


def test_needs_info_and_blocked_lanes_follow_completeness_blockers() -> None:
    """Completeness gaps route declarations to needs-info or blocked queues."""

    needs_info = _resolution(
        "decl-needs-info",
        extra_fields=[_missing_field("origin", ReviewerRole.ORIGIN_REVIEWER)],
    )
    blocked = _resolution(
        "decl-blocked",
        extra_fields=[
            _missing_field(
                "taric",
                ReviewerRole.REGULATORY_REVIEWER,
                status=DeclarationCompletenessStatus.CONFLICTING,
            )
        ],
    )

    queue = build_declaration_approval_queue([needs_info, blocked])

    assert queue.items[0].primary_lane is DeclarationApprovalQueueLane.NEEDS_INFO
    assert queue.items[0].follow_up_questions == ("Provide origin evidence.",)
    assert queue.items[1].primary_lane is DeclarationApprovalQueueLane.BLOCKED
    assert queue.blocked_count == 1
    assert len(queue.bucket(DeclarationApprovalQueueLane.NEEDS_INFO).items) == 2


def test_rejected_and_superseded_lanes_are_derived_from_approval_records() -> None:
    """Queue-only rejected and superseded lanes do not change core approval states."""

    rejected = ApprovalRecord(
        target_id="decl-rejected",
        target_type=ApprovalTargetType.DECLARATION,
    ).with_decision(
        _decision(
            "decl-rejected",
            ApprovalTargetType.DECLARATION,
            ApprovalState.BLOCKED,
            ReviewerRole.PREPARER,
            decision_id="reject:decl-rejected",
            reason="Rejected by broker review.",
        )
    )
    superseded = _final_approval_record("decl-superseded").with_decision(
        _decision(
            "decl-superseded",
            ApprovalTargetType.DECLARATION,
            ApprovalState.SUPERSEDED,
            ReviewerRole.DECLARATION_APPROVER,
            decision_id="supersede:decl-superseded",
            superseded_by_decision_id="replacement-decl-002",
        )
    )

    queue = build_declaration_approval_queue(
        [_resolution("decl-rejected"), _resolution("decl-superseded")],
        approval_records=[rejected, superseded],
    )

    assert queue.items[0].primary_lane is DeclarationApprovalQueueLane.REJECTED
    assert queue.items[1].primary_lane is DeclarationApprovalQueueLane.SUPERSEDED
    assert len(queue.bucket(DeclarationApprovalQueueLane.REJECTED).items) == 1
    assert len(queue.bucket(DeclarationApprovalQueueLane.SUPERSEDED).items) == 1


def test_waiver_signoff_is_explicitly_tracked() -> None:
    """Waived completeness fields create waiver signoff requirements."""

    unsigned_waiver = DeclarationCompletenessWaiver(
        waiver_id="waiver-origin-proof",
        field_key="origin.evidence",
        line_id="line-001",
        reason="Supplier declaration will be held by broker.",
    )
    signed_waiver = unsigned_waiver.model_copy(update={"waiver_id": "waiver-signed", "reviewer": "Mira"})
    unsigned_field = _missing_field("origin", ReviewerRole.ORIGIN_REVIEWER)
    unsigned_field = unsigned_field.model_copy(
        update={
            "status": DeclarationCompletenessStatus.WAIVED,
            "blocking": False,
            "waiver": unsigned_waiver,
        }
    )
    signed_field = unsigned_field.model_copy(update={"waiver": signed_waiver})

    unsigned_queue = build_declaration_approval_queue([_resolution(extra_fields=[unsigned_field])])
    signed_queue = build_declaration_approval_queue([_resolution(extra_fields=[signed_field])])

    unsigned_requirement = next(
        requirement
        for requirement in unsigned_queue.items[0].signoff_requirements
        if requirement.area is DeclarationApprovalSignoffArea.WAIVERS
    )
    signed_requirement = next(
        requirement
        for requirement in signed_queue.items[0].signoff_requirements
        if requirement.area is DeclarationApprovalSignoffArea.WAIVERS
    )

    assert unsigned_requirement.status is DeclarationApprovalSignoffStatus.PENDING
    assert signed_requirement.status is DeclarationApprovalSignoffStatus.SIGNED_OFF
