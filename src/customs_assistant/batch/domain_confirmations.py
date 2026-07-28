"""Pure confirmation actions over current Customs Decisions table lineage."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from customs_assistant.batch.action_readiness import (
    BatchWorkflowAction,
    build_action_readiness,
)
from customs_assistant.batch.customs_decision_table import (
    CustomsDecisionCellState,
    CustomsDecisionTableRow,
    build_customs_decision_table,
)
from customs_assistant.batch.declaration_classification import (
    approve_declaration_classification,
)
from customs_assistant.batch.document_intelligence.snapshots import DerivedArtifactKind
from customs_assistant.batch.domain_confirmation_models import (
    DeclarationApprovalAction,
    DomainConfirmationAction,
    DomainConfirmationBlocker,
    DomainConfirmationDomain,
    DomainConfirmationPanelState,
    DomainConfirmationRecord,
    DomainConfirmationRequest,
    DomainConfirmationResult,
)

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob


_DOMAIN_ACTIONS = {
    DomainConfirmationDomain.CLASSIFICATION: BatchWorkflowAction.CONFIRM_CLASSIFICATION,
    DomainConfirmationDomain.ORIGIN: BatchWorkflowAction.CONFIRM_ORIGIN,
    DomainConfirmationDomain.VALUATION: BatchWorkflowAction.CONFIRM_VALUATION,
}
_DOMAIN_LABELS = {
    DomainConfirmationDomain.CLASSIFICATION: "Confirm classification",
    DomainConfirmationDomain.ORIGIN: "Confirm origin",
    DomainConfirmationDomain.VALUATION: "Confirm valuation",
}
_CONFIRMABLE_STATES = {
    CustomsDecisionCellState.PROPOSED,
    CustomsDecisionCellState.CONFIRMED,
    CustomsDecisionCellState.NEEDS_REVIEW,
}


def build_domain_confirmation_panel_state(
    job: BatchJob,
    *,
    line_id: str,
) -> DomainConfirmationPanelState:
    """Project independent confirmation controls for one current declaration line."""

    projection = build_customs_decision_table(job)
    row = next((candidate for candidate in projection.rows if candidate.line_id == line_id), None)
    actions = [
        _build_domain_action(job, domain=domain, line_id=line_id, row=row, projection=projection)
        for domain in DomainConfirmationDomain
    ]
    aggregate = build_action_readiness(job, BatchWorkflowAction.APPROVE_FOR_DECLARATION)
    return DomainConfirmationPanelState(
        line_id=line_id,
        actions=actions,
        declaration_approval=DeclarationApprovalAction(
            allowed=aggregate.allowed,
            blockers=_readiness_blockers(aggregate.blockers),
        ),
    )


def record_domain_confirmation(
    job: BatchJob,
    *,
    request: DomainConfirmationRequest,
    actor_id: str,
    occurred_at: datetime | None = None,
) -> DomainConfirmationResult:
    """Append a current reviewer confirmation or return deterministic blockers.

    The request is compared to the action projection rather than trusted as a
    source of lineage. This prevents a stale side panel from confirming a
    newer packet snapshot or a different domain decision.
    """

    action = _action_for_request(job, request)
    if action is None:
        return DomainConfirmationResult(
            accepted=False,
            blockers=[
                DomainConfirmationBlocker(
                    reason_code="domain_confirmation.line_not_found",
                    message="The selected declaration line is not available in the current Customs Decisions table.",
                )
            ],
        )
    if (
        action.source_snapshot_id != request.source_snapshot_id
        or action.source_snapshot_sha256 != request.source_snapshot_sha256
    ):
        return DomainConfirmationResult(
            accepted=False,
            blockers=[
                DomainConfirmationBlocker(
                    reason_code="domain_confirmation.snapshot_mismatch",
                    message="The displayed packet snapshot is no longer current. Refresh the decision before confirming.",
                )
            ],
        )
    if action.decision_id != request.decision_id:
        return DomainConfirmationResult(
            accepted=False,
            blockers=[
                DomainConfirmationBlocker(
                    reason_code="domain_confirmation.decision_mismatch",
                    message="The displayed domain decision is no longer current. Refresh the decision before confirming.",
                )
            ],
        )
    if action.confirmation is not None:
        return DomainConfirmationResult(
            accepted=True,
            idempotent=True,
            confirmation=action.confirmation,
        )
    if not action.allowed:
        return DomainConfirmationResult(accepted=False, blockers=action.blockers)

    recorded_at = occurred_at or datetime.now(UTC)
    if recorded_at.tzinfo is None or recorded_at.utcoffset() is None:
        raise ValueError("domain confirmation timestamp must be timezone-aware")
    identity = _confirmation_identity(
        domain=request.domain,
        line_id=request.line_id,
        snapshot_id=request.source_snapshot_id,
        snapshot_sha256=request.source_snapshot_sha256,
        decision_id=request.decision_id,
        actor_id=actor_id,
    )
    confirmation = DomainConfirmationRecord(
        confirmation_id=f"domain-confirmation:{identity}",
        idempotency_key=f"domain-confirmation:{identity}",
        domain=request.domain,
        line_id=request.line_id,
        group_id=action.group_id,
        source_snapshot_id=request.source_snapshot_id,
        source_snapshot_sha256=request.source_snapshot_sha256,
        decision_id=request.decision_id,
        actor_id=actor_id,
        created_at=recorded_at,
        reviewer_comment=request.reviewer_comment,
    )
    approved_workbench = None
    if request.domain is DomainConfirmationDomain.CLASSIFICATION:
        item = next(
            (candidate for candidate in job.items if candidate.line_id == request.line_id),
            None,
        )
        workbench = next(
            (
                candidate
                for candidate in job.declaration_classification_workbenches
                if candidate.line_id == request.line_id
            ),
            None,
        )
        if item is not None and workbench is not None:
            selected_code = item.reviewer_candidate_code or item.taric_code or ""
            try:
                approved_workbench = approve_declaration_classification(
                    workbench,
                    selected_taric_code=selected_code,
                    reviewer=actor_id,
                    notes=request.reviewer_comment or "",
                )
            except ValueError:
                return DomainConfirmationResult(
                    accepted=False,
                    blockers=[
                        DomainConfirmationBlocker(
                            reason_code="classification.selected_candidate_invalid",
                            message=(
                                "The current 10-digit TARIC candidate is no longer available; "
                                "select a current candidate before confirming classification."
                            ),
                        )
                    ],
                )
    job.domain_confirmations.append(confirmation)
    if request.domain is DomainConfirmationDomain.CLASSIFICATION:
        item = next(
            (candidate for candidate in job.items if candidate.line_id == request.line_id),
            None,
        )
        if item is not None:
            item.classification_candidate_confirmed = True
            item.classification_confirmation_notes = request.reviewer_comment
        if approved_workbench is not None:
            job.declaration_classification_workbenches = [
                approved_workbench if candidate.line_id == request.line_id else candidate
                for candidate in job.declaration_classification_workbenches
            ]
            job.classification_workbenches = [
                approved_workbench if candidate.line_id == request.line_id else candidate
                for candidate in job.classification_workbenches
            ]
    elif request.domain is DomainConfirmationDomain.ORIGIN:
        item = next(
            (candidate for candidate in job.items if candidate.line_id == request.line_id),
            None,
        )
        if item is not None:
            item.origin_reviewer_confirmed = True
    elif request.domain is DomainConfirmationDomain.VALUATION:
        item = next(
            (candidate for candidate in job.items if candidate.line_id == request.line_id),
            None,
        )
        if item is not None:
            item.valuation_reviewer_confirmed = True
    return DomainConfirmationResult(accepted=True, confirmation=confirmation)


def invalidate_domain_confirmations(
    job: BatchJob,
    *,
    affected_line_ids: set[str],
    reason: str,
    occurred_at: datetime | None = None,
) -> int:
    """Invalidate retained audit records after a material packet or line edit."""

    if not affected_line_ids:
        return 0
    invalidated_at = occurred_at or datetime.now(UTC)
    if invalidated_at.tzinfo is None or invalidated_at.utcoffset() is None:
        raise ValueError("domain confirmation invalidation timestamp must be timezone-aware")
    changed = 0
    records: list[DomainConfirmationRecord] = []
    for confirmation in job.domain_confirmations:
        if confirmation.line_id in affected_line_ids and confirmation.invalidated_at is None:
            records.append(
                confirmation.model_copy(
                    update={
                        "invalidated_at": invalidated_at,
                        "invalidation_reason": reason,
                    }
                )
            )
            changed += 1
        else:
            records.append(confirmation)
    job.domain_confirmations = records
    for item in job.items:
        if item.line_id in affected_line_ids:
            item.classification_candidate_confirmed = False
            item.classification_confirmation_notes = None
            item.origin_reviewer_confirmed = False
            item.valuation_reviewer_confirmed = False
    return changed


def current_domain_confirmation(
    job: BatchJob,
    *,
    domain: DomainConfirmationDomain,
    line_id: str,
) -> DomainConfirmationRecord | None:
    """Return the active reviewer decision for the current packet snapshot."""

    ledger = getattr(job, "packet_snapshot_ledger", None)
    if ledger is None or not getattr(ledger, "snapshots", ()):
        return None
    snapshot = ledger.current_snapshot
    return next(
        (
            item
            for item in reversed(job.domain_confirmations)
            if item.domain is domain
            and item.line_id == line_id
            and item.source_snapshot_id == snapshot.snapshot_id
            and item.source_snapshot_sha256 == snapshot.content_sha256
            and item.invalidated_at is None
        ),
        None,
    )


def _build_domain_action(
    job: BatchJob,
    *,
    domain: DomainConfirmationDomain,
    line_id: str,
    row: CustomsDecisionTableRow | None,
    projection: object,
) -> DomainConfirmationAction:
    action = DomainConfirmationAction(
        domain=domain,
        label=_DOMAIN_LABELS[domain],
        line_id=line_id,
    )
    if row is None:
        reason_codes = list(getattr(projection, "blocker_reason_codes", ()) or ())
        return action.model_copy(
            update={
                "blockers": [
                    DomainConfirmationBlocker(
                        reason_code=reason_codes[0] if reason_codes else "customs_decisions.line_not_available",
                        message="A current Customs Decisions row is required before confirming this domain.",
                    )
                ]
            }
        )

    cell = _cell_for_domain(row, domain)
    blockers = _cell_blockers(domain, cell)
    if domain is DomainConfirmationDomain.CLASSIFICATION:
        candidate_blocker = _classification_candidate_blocker(job, row=row)
        if candidate_blocker is not None:
            blockers.append(candidate_blocker)
    artifact_blocker = _domain_artifact_blocker(job, domain=domain, row=row)
    if artifact_blocker is not None:
        blockers.append(artifact_blocker)
    readiness = build_action_readiness(job, _DOMAIN_ACTIONS[domain], line_id=line_id)
    blockers.extend(_readiness_blockers(readiness.blockers))
    existing = _current_confirmation(
        job,
        domain=domain,
        line_id=line_id,
        snapshot_id=row.source_snapshot_id,
        snapshot_sha256=row.source_snapshot_sha256,
        decision_id=cell.decision_id,
    )
    item = next((candidate for candidate in job.items if candidate.line_id == line_id), None)
    review_reasons: list[str] = []
    for domain_state in getattr(getattr(item, "filing_readiness", None), "domains", ()):
        if str(getattr(domain_state, "domain", "")) != domain.value:
            continue
        review_reasons.extend(str(reason) for reason in domain_state.blocking_reasons if str(reason))
    if domain is DomainConfirmationDomain.CLASSIFICATION and item is not None:
        attributes = [
            str(value).strip()
            for value in getattr(item, "missing_classification_attributes", ())
            if str(value).strip()
        ]
        if attributes:
            review_reasons.append(
                "Expert override of unresolved classification attributes: "
                + ", ".join(attributes)
            )
    if domain is DomainConfirmationDomain.ORIGIN:
        reason_codes = {
            str(value).strip()
            for value in getattr(cell, "reason_codes", ())
            if str(value).strip()
        }
        if "agreement_selection" in reason_codes:
            review_reasons.append(
                "Product origin can be confirmed now; customs treatment is reviewed separately."
            )
    return DomainConfirmationAction(
        domain=domain,
        label=_DOMAIN_LABELS[domain],
        line_id=line_id,
        group_id=row.group_id,
        source_snapshot_id=row.source_snapshot_id,
        source_snapshot_sha256=row.source_snapshot_sha256,
        decision_id=cell.decision_id,
        allowed=not blockers,
        confirmed=existing is not None,
        blockers=_dedupe_blockers(blockers),
        review_reasons=list(dict.fromkeys(review_reasons)),
        confirmation=existing,
    )


def _cell_for_domain(row: CustomsDecisionTableRow, domain: DomainConfirmationDomain) -> object:
    if domain is DomainConfirmationDomain.CLASSIFICATION:
        return row.taric
    if domain is DomainConfirmationDomain.ORIGIN:
        return row.origin
    return row.customs_value


def _domain_artifact_blocker(
    job: BatchJob,
    *,
    domain: DomainConfirmationDomain,
    row: CustomsDecisionTableRow,
) -> DomainConfirmationBlocker | None:
    """Require the domain result to retain exact current artifact lineage."""

    kind = {
        DomainConfirmationDomain.CLASSIFICATION: DerivedArtifactKind.CLASSIFICATION,
        DomainConfirmationDomain.ORIGIN: DerivedArtifactKind.ORIGIN,
        DomainConfirmationDomain.VALUATION: DerivedArtifactKind.VALUATION,
    }[domain]
    handoff = getattr(job, "approved_extraction_handoff", None)
    dependency_sha256 = getattr(handoff, "line_set_sha256", None)
    artifacts = [
        artifact
        for artifact in job.derived_snapshot_artifacts
        if artifact.kind is kind
    ]
    if any(
        artifact.is_current(
            snapshot_id=row.source_snapshot_id,
            snapshot_sha256=row.source_snapshot_sha256,
            dependency_sha256=dependency_sha256,
        )
        for artifact in artifacts
    ):
        return None
    reason_code = (
        f"{domain.value}.snapshot_stale"
        if artifacts
        else f"{domain.value}.snapshot_unverified"
    )
    return DomainConfirmationBlocker(
        reason_code=reason_code,
        message=f"The current {domain.value} result must be refreshed before confirmation.",
    )


def _classification_candidate_blocker(
    job: BatchJob,
    *,
    row: CustomsDecisionTableRow,
) -> DomainConfirmationBlocker | None:
    """Require an explicitly selected candidate before classification confirmation."""

    workbenches = (
        job.declaration_classification_workbenches or job.classification_workbenches
    )
    workbench = next((item for item in workbenches if item.line_id == row.line_id), None)
    selected_code = getattr(getattr(workbench, "decision", None), "selected_taric_code", None)
    candidate_codes = {
        str(getattr(candidate, "taric_code", ""))
        for candidate in getattr(workbench, "candidates", ())
        if bool(getattr(candidate, "selected", False))
    }
    if selected_code or candidate_codes:
        return None
    return DomainConfirmationBlocker(
        reason_code="classification.selected_candidate_missing",
        message="Select a classification candidate before confirming classification.",
    )


def _cell_blockers(domain: DomainConfirmationDomain, cell: object) -> list[DomainConfirmationBlocker]:
    state = getattr(cell, "state", CustomsDecisionCellState.NOT_CHECKED)
    reasons = [str(value) for value in getattr(cell, "reason_codes", ()) if str(value)]
    blockers: list[DomainConfirmationBlocker] = []
    reviewer_value_is_available = bool(
        state is CustomsDecisionCellState.REQUIRES_INPUT
        and (
            (
                domain is DomainConfirmationDomain.ORIGIN
                and getattr(cell, "country_code", None)
            )
            or (
                domain is DomainConfirmationDomain.VALUATION
                and getattr(cell, "amount", None) is not None
            )
        )
    )
    if state not in _CONFIRMABLE_STATES and not reviewer_value_is_available:
        blockers.append(
            DomainConfirmationBlocker(
                reason_code=reasons[0] if reasons else f"{domain.value}.not_ready",
                message=" ".join(reasons) if reasons else f"{_DOMAIN_LABELS[domain]} is not ready.",
            )
        )
    if not getattr(cell, "decision_id", None):
        blockers.append(
            DomainConfirmationBlocker(
                reason_code=f"{domain.value}.decision_id_missing",
                message=f"A current {_DOMAIN_LABELS[domain].lower()} decision is required.",
            )
        )
    if domain is DomainConfirmationDomain.ORIGIN and not getattr(cell, "country_code", None):
        blockers.append(
            DomainConfirmationBlocker(
                reason_code="origin.product_origin_missing",
                message="Product origin evidence is required; movement evidence alone is not product-origin proof.",
            )
        )
    if domain is DomainConfirmationDomain.VALUATION:
        if getattr(cell, "amount", None) is None:
            blockers.append(
                DomainConfirmationBlocker(
                    reason_code="valuation.customs_value_missing",
                    message="A customs value is required before valuation can be confirmed.",
                )
            )
        if not getattr(cell, "currency", None):
            blockers.append(
                DomainConfirmationBlocker(
                    reason_code="valuation.currency_missing",
                    message="A customs-value currency is required before valuation can be confirmed.",
                )
            )
        if not getattr(cell, "method", None):
            blockers.append(
                DomainConfirmationBlocker(
                    reason_code="valuation.method_missing",
                    message="A valuation method is required before valuation can be confirmed.",
                )
            )
        if bool(getattr(cell, "provisional", False)):
            blockers.append(
                DomainConfirmationBlocker(
                    reason_code="valuation.provisional",
                    message="A provisional valuation cannot be confirmed as final.",
                )
            )
    return blockers


def _action_for_request(
    job: BatchJob,
    request: DomainConfirmationRequest,
) -> DomainConfirmationAction | None:
    """Return the action matching a request's line and domain."""

    panel = build_domain_confirmation_panel_state(job, line_id=request.line_id)
    return next((item for item in panel.actions if item.domain is request.domain), None)


def _current_confirmation(
    job: BatchJob,
    *,
    domain: DomainConfirmationDomain,
    line_id: str,
    snapshot_id: str,
    snapshot_sha256: str,
    decision_id: str | None,
) -> DomainConfirmationRecord | None:
    if not decision_id:
        return None
    return next(
        (
            item
            for item in job.domain_confirmations
            if item.domain is domain
            and item.line_id == line_id
            and item.source_snapshot_id == snapshot_id
            and item.source_snapshot_sha256 == snapshot_sha256
            and item.decision_id == decision_id
            and item.invalidated_at is None
        ),
        None,
    )


def _readiness_blockers(blockers: list[object]) -> list[DomainConfirmationBlocker]:
    return [
        DomainConfirmationBlocker(
            reason_code=str(getattr(item, "reason_code", "domain_confirmation.blocked")),
            message=str(getattr(item, "message", "Confirmation is blocked.")),
        )
        for item in blockers
    ]


def _dedupe_blockers(
    blockers: list[DomainConfirmationBlocker],
) -> list[DomainConfirmationBlocker]:
    seen: set[tuple[str, str]] = set()
    ordered: list[DomainConfirmationBlocker] = []
    for blocker in blockers:
        key = (blocker.reason_code, blocker.message)
        if key not in seen:
            seen.add(key)
            ordered.append(blocker)
    return ordered


def _confirmation_identity(
    *,
    domain: DomainConfirmationDomain,
    line_id: str,
    snapshot_id: str,
    snapshot_sha256: str,
    decision_id: str,
    actor_id: str,
) -> str:
    value = "|".join(
        (domain.value, line_id, snapshot_id, snapshot_sha256, decision_id, actor_id)
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
