"""Read-only action readiness over existing BATCH workflow contracts.

This module deliberately projects existing validation, snapshot, filing, and
BG415A contracts.  It must not become a producer of those contracts or mutate
the supplied job.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from customs_assistant.batch.filing_readiness import evaluate_batch_line_filing_readiness

if TYPE_CHECKING:
    from customs_assistant.batch.domain_readiness import BatchReadinessAggregate
    from customs_assistant.batch.models import BatchJob, ProcessedLineItem


class BatchWorkflowAction(StrEnum):
    """Actions whose safety can be projected from the current batch state."""

    RUN_CUSTOMS_DECISIONS = "run_customs_decisions"
    CONFIRM_CLASSIFICATION = "confirm_classification"
    CONFIRM_ORIGIN = "confirm_origin"
    CONFIRM_VALUATION = "confirm_valuation"
    APPROVE_FOR_DECLARATION = "approve_for_declaration"
    CREATE_BG415A_SNAPSHOT = "create_bg415a_snapshot"
    DOWNLOAD_BG415A_DRAFT = "download_bg415a_draft"


class ActionBlocker(BaseModel):
    """One stable, safe-to-display reason an action is blocked or warned."""

    reason_code: str
    message: str
    source_issue_ids: list[str] = Field(default_factory=list)
    field_keys: list[str] = Field(default_factory=list)
    affected_line_ids: list[str] = Field(default_factory=list)


class ActionReadiness(BaseModel):
    """Deterministic readiness result for one exact user action."""

    action: BatchWorkflowAction
    allowed: bool
    blockers: list[ActionBlocker] = Field(default_factory=list)
    warnings: list[ActionBlocker] = Field(default_factory=list)


_DEFERRED_VALIDATION_ISSUE_MAPPINGS = (
    ("origin_country_mismatch", "country.origin_country"),
    ("certificate_markers_missing:", "origin.certificate_completeness"),
    ("certificate_goods_row_coverage:", "certificate.goods_rows"),
    ("certificate_origin_country_conflict:", "country.origin_country"),
    ("valuation_missing_freight", "valuation.freight"),
    ("valuation_missing_insurance", "valuation.insurance"),
    ("valuation_missing_incoterm", "valuation.incoterm"),
)
_SUPPORTING_OCR_ISSUE_MAPPINGS = (
    ("ocr_routing_review:", "ocr.routing"),
    ("ocr_quality:", "ocr.quality"),
)


class Bg415ADownloadAuthorization(BaseModel):
    """Actor-scoped authorization projected from the durable BG415A store.

    A route must create this contract only after it has loaded the exact
    declaration snapshot, active approval, and acknowledgement record from
    ``Bg415ASnapshotExportStore``. Keeping it as an input preserves the
    action projection's no-I/O guarantee and avoids a parallel mutable state
    on ``BatchJob``.
    """

    declaration_snapshot_id: str = Field(min_length=1)
    declaration_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_snapshot_id: str = Field(min_length=1)
    packet_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    owner_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    declaration_approval_id: str = Field(min_length=1)
    declaration_approval_snapshot_id: str = Field(min_length=1)
    declaration_approval_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledgement_id: str = Field(min_length=1)
    acknowledgement_snapshot_id: str = Field(min_length=1)
    acknowledgement_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def build_action_readiness(
    job: BatchJob,
    action: BatchWorkflowAction,
    *,
    line_id: str | None = None,
    actor_id: str | None = None,
    bg415a_download_authorization: Bg415ADownloadAuthorization | None = None,
    readiness_aggregate: BatchReadinessAggregate | None = None,
) -> ActionReadiness:
    """Project whether a specific action is safe for the current job state.

    The builder has no side effects and performs no provider, network, or
    persistence I/O. Existing contracts remain authoritative; absent evidence
    is represented as a conservative blocker rather than success. A BG415A
    action can receive the current canonical aggregate returned by the
    mapper/XSD check; this avoids treating the pre-export job aggregate as if
    it had executed export-only checks.
    """

    blockers: list[ActionBlocker] = []
    warnings: list[ActionBlocker] = []

    if action is BatchWorkflowAction.RUN_CUSTOMS_DECISIONS:
        decision_blockers, decision_warnings = _customs_decision_readiness(job)
        blockers.extend(decision_blockers)
        warnings.extend(decision_warnings)
    elif action in {
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        BatchWorkflowAction.CONFIRM_ORIGIN,
        BatchWorkflowAction.CONFIRM_VALUATION,
    }:
        context_blockers, item = _line_action_context(job, line_id=line_id)
        blockers.extend(context_blockers)
        if item is not None:
            domain = {
                BatchWorkflowAction.CONFIRM_CLASSIFICATION: "classification",
                BatchWorkflowAction.CONFIRM_ORIGIN: "origin",
                BatchWorkflowAction.CONFIRM_VALUATION: "valuation",
            }[action]
            blockers.extend(_domain_confirmation_blockers(item, domain=domain))
    elif action is BatchWorkflowAction.APPROVE_FOR_DECLARATION:
        blockers.extend(_snapshot_context_blockers(job))
        blockers.extend(_declaration_approval_blockers(job))
    elif action is BatchWorkflowAction.CREATE_BG415A_SNAPSHOT:
        blockers.extend(_snapshot_context_blockers(job))
        bg_blockers, bg_warnings = _bg415a_readiness_blockers(job, aggregate=readiness_aggregate)
        blockers.extend(bg_blockers)
        warnings.extend(bg_warnings)
    elif action is BatchWorkflowAction.DOWNLOAD_BG415A_DRAFT:
        blockers.extend(_snapshot_context_blockers(job))
        bg_blockers, bg_warnings = _bg415a_readiness_blockers(job, aggregate=readiness_aggregate)
        blockers.extend(bg_blockers)
        warnings.extend(bg_warnings)
        blockers.extend(
            _bg415a_approval_acknowledgement_blockers(
                job,
                actor_id=actor_id,
                authorization=bg415a_download_authorization,
            )
        )

    ordered_blockers = _ordered(blockers)
    ordered_warnings = _ordered(warnings)
    return ActionReadiness(
        action=action,
        allowed=not ordered_blockers,
        blockers=ordered_blockers,
        warnings=ordered_warnings,
    )


def _customs_decision_readiness(job: BatchJob) -> tuple[list[ActionBlocker], list[ActionBlocker]]:
    blockers = _snapshot_context_blockers(job)
    warnings: list[ActionBlocker] = []
    bundle = getattr(job, "document_bundle", None)
    primary_ids = _primary_document_ids(bundle)
    if not primary_ids:
        blockers.append(
            _blocker(
                "missing_primary_goods_invoice",
                "A resolved primary commercial invoice is required before customs decisions.",
                field_keys=["document.primary_goods_document"],
            )
        )

    report = getattr(job, "document_validation_report", None)
    issues = tuple(getattr(report, "issues", ()) or ())
    if report is not None and not bool(getattr(report, "can_process", True)) and not issues:
        blockers.append(
            _blocker(
                "document_validation.not_processable",
                "Document validation does not permit downstream processing.",
            )
        )
    for issue in issues:
        if _issue_severity(issue) != "blocking":
            continue
        projected = _validation_issue_blocker(issue)
        if _is_later_domain_issue(issue, primary_ids=primary_ids):
            warnings.append(projected)
        else:
            blockers.append(projected)

    handoff = getattr(job, "approved_extraction_handoff", None)
    lines = tuple(getattr(handoff, "normalized_lines", ()) or ()) if handoff is not None else ()
    if not lines:
        blockers.append(
            _blocker(
                "pre_decision_no_normalized_goods_lines",
                "At least one safe normalized declaration line is required before customs decisions.",
                field_keys=["goods.line_items"],
            )
        )
    warnings.extend(_decision_domain_warnings(job))
    return blockers, warnings


def _decision_domain_warnings(job: BatchJob) -> list[ActionBlocker]:
    """Surface incomplete domain work without turning it into a decision gate."""

    warnings: list[ActionBlocker] = []
    for item in tuple(getattr(job, "items", ()) or ()):
        filing = getattr(item, "filing_readiness", None)
        if filing is None:
            continue
        line_id = str(getattr(item, "line_id", "") or "")
        for readiness in tuple(getattr(filing, "domains", ()) or ()):
            domain = str(getattr(readiness, "domain", ""))
            finality = str(getattr(readiness, "finality", ""))
            reasons = list(getattr(readiness, "blocking_reasons", ()) or ())
            required = list(getattr(readiness, "required_evidence", ()) or ())
            if finality == "final" and not reasons and not required:
                continue
            warnings.append(
                _blocker(
                    f"{domain}.needs_review",
                    str(reasons[0]) if reasons else f"{domain.capitalize()} remains incomplete.",
                    field_keys=[str(getattr(readiness, "field_key", f"{domain}.finality"))],
                    affected_line_ids=[line_id] if line_id else [],
                )
            )
    return warnings


def _line_action_context(
    job: BatchJob,
    *,
    line_id: str | None,
) -> tuple[list[ActionBlocker], ProcessedLineItem | None]:
    blockers = _snapshot_context_blockers(job)
    items = list(getattr(job, "items", ()) or ())
    selected = line_id
    if selected is None and len(items) == 1:
        selected = str(getattr(items[0], "line_id", "") or "")
    if not selected:
        return (
            [
                *blockers,
                _blocker(
                    "action.line_id_required",
                    "Select one declaration line before confirming a domain decision.",
                    field_keys=["line_id"],
                ),
            ],
            None,
        )
    item = next((candidate for candidate in items if str(getattr(candidate, "line_id", "")) == selected), None)
    if item is None:
        return (
            [
                *blockers,
                _blocker(
                    "action.line_not_found",
                    "The selected declaration line is not available in the current job.",
                    affected_line_ids=[selected],
                ),
            ],
            None,
        )
    handoff = getattr(job, "approved_extraction_handoff", None)
    handoff_line_ids = {
        str(getattr(line, "line_id", ""))
        for line in tuple(getattr(handoff, "normalized_lines", ()) or ())
    }
    if selected not in handoff_line_ids:
        blockers.append(
            _blocker(
                "approved_handoff.line_not_in_snapshot",
                "The selected line is not bound to the current approved packet snapshot.",
                affected_line_ids=[selected],
            )
        )
    return blockers, item


def _snapshot_context_blockers(job: BatchJob) -> list[ActionBlocker]:
    """Return fail-closed current snapshot, handoff, and line-set blockers."""

    blockers: list[ActionBlocker] = []
    ledger = getattr(job, "packet_snapshot_ledger", None)
    if ledger is None:
        return [
            _blocker(
                "approved_handoff.snapshot_not_available",
                "A current approved packet snapshot is required for this action.",
                field_keys=["packet.snapshot"],
            )
        ]
    try:
        snapshot = ledger.current_snapshot
    except (AttributeError, ValueError):
        return [
            _blocker(
                "approved_handoff.snapshot_not_available",
                "A current approved packet snapshot is required for this action.",
                field_keys=["packet.snapshot"],
            )
        ]
    if (
        str(getattr(ledger, "packet_id", "")) != str(getattr(job, "job_id", ""))
        or str(getattr(ledger, "owner_id", "")) != str(getattr(job, "owner_id", ""))
        or str(getattr(snapshot, "packet_id", "")) != str(getattr(job, "job_id", ""))
        or str(getattr(snapshot, "owner_id", "")) != str(getattr(job, "owner_id", ""))
    ):
        blockers.append(
            _blocker(
                "approved_handoff.owner_or_packet_mismatch",
                "The current packet snapshot does not belong to this job owner.",
                field_keys=["packet.snapshot"],
            )
        )
    approval = getattr(ledger, "active_approval", None)
    if approval is None:
        blockers.append(
            _blocker(
                "approved_handoff.snapshot_not_approved",
                "Approve the current packet snapshot before performing this action.",
                field_keys=["packet.snapshot"],
            )
        )
    handoff = getattr(job, "approved_extraction_handoff", None)
    if handoff is None:
        blockers.append(
            _blocker(
                "approved_handoff.not_available",
                "The approved extraction handoff is not available for the current snapshot.",
                field_keys=["packet.handoff"],
            )
        )
    else:
        status = str(getattr(getattr(handoff, "status", None), "value", getattr(handoff, "status", "")))
        if status != "ready":
            handoff_issues = tuple(getattr(handoff, "issues", ()) or ())
            if handoff_issues:
                blockers.extend(
                    _blocker(
                        str(getattr(issue, "issue_id", "approved_handoff.not_ready")),
                        str(getattr(issue, "reason", "The approved extraction handoff is not ready.")),
                    )
                    for issue in handoff_issues
                )
            else:
                blockers.append(
                    _blocker(
                        f"approved_handoff.{status or 'not_checked'}",
                        "The approved extraction handoff is not ready for this action.",
                        field_keys=["packet.handoff"],
                    )
                )
        if (
            str(getattr(handoff, "snapshot_id", "")) != str(getattr(snapshot, "snapshot_id", ""))
            or str(getattr(handoff, "snapshot_sha256", "")) != str(getattr(snapshot, "content_sha256", ""))
        ):
            blockers.append(
                _blocker(
                    "approved_handoff.snapshot_mismatch",
                    "The approved extraction handoff was built from a different packet snapshot.",
                    field_keys=["packet.handoff"],
                )
            )
    integrity = getattr(job, "line_set_integrity", None)
    if integrity is None:
        blockers.append(
            _blocker(
                "line_set.not_checked",
                "Global declaration-line integrity has not been checked.",
                field_keys=["goods.line_items"],
            )
        )
    else:
        integrity_status = str(
            getattr(getattr(integrity, "status", None), "value", getattr(integrity, "status", ""))
        )
        if integrity_status != "ready":
            integrity_issues = tuple(getattr(integrity, "issues", ()) or ())
            if integrity_issues:
                blockers.extend(
                    _blocker(
                        str(getattr(issue, "issue_id", "line_set.blocked")),
                        str(getattr(issue, "reason", "Global declaration-line integrity is not safe.")),
                        field_keys=[str(getattr(issue, "code", "goods.line_items"))],
                        affected_line_ids=[str(value) for value in getattr(issue, "affected_source_line_ids", ())],
                    )
                    for issue in integrity_issues
                )
            else:
                blockers.append(
                    _blocker(
                        f"line_set.{integrity_status or 'not_checked'}",
                        "Global declaration-line integrity must be ready before this action.",
                        field_keys=["goods.line_items"],
                    )
                )
    return blockers


def _domain_confirmation_blockers(item: ProcessedLineItem, *, domain: str) -> list[ActionBlocker]:
    line_id = str(getattr(item, "line_id", "") or "")
    filing = getattr(item, "filing_readiness", None)
    if filing is None:
        filing = evaluate_batch_line_filing_readiness(item)
    readiness = next(
        (candidate for candidate in getattr(filing, "domains", ()) if getattr(candidate, "domain", "") == domain),
        None,
    )
    if domain == "classification":
        code = str(getattr(item, "taric_code", "") or "").strip()
        if not code:
            return [
                _blocker(
                    "classification.taric_code_missing",
                    "Select a TARIC code before confirming classification.",
                    field_keys=["classification.code"],
                    affected_line_ids=[line_id],
                )
            ]
        if not (code.isdigit() and len(code) == 10):
            return [
                _blocker(
                    "classification.taric_code_incomplete",
                    "A complete 10-digit TARIC code is required before confirming classification.",
                    field_keys=["classification.code"],
                    affected_line_ids=[line_id],
                )
            ]
        # Missing AI attributes explain why expert review is required, but do
        # not veto an explicit reviewer selection of a complete 10-digit code.
        # The selected candidate and immutable snapshot remain separately
        # enforced by the domain-confirmation projection.
        if readiness is None:
            return [
                _blocker(
                    "classification.not_checked",
                    "Classification readiness has not been checked for this line.",
                    field_keys=["classification.finality"],
                    affected_line_ids=[line_id],
                )
            ]
        if _only_pending_classification_confirmation(readiness):
            return []
        return _domain_readiness_blockers(readiness, line_id=line_id)
    if domain == "origin" and str(getattr(item, "origin_country", "") or "").strip():
        # The confirmation action is the reviewer-owned resolution of an
        # otherwise review-required country decision.  Product-origin
        # presence is checked independently from A.TR/treatment evidence.
        return []
    if domain == "valuation":
        review = getattr(item, "valuation_cascade_review", None)
        if hasattr(review, "model_dump"):
            review = review.model_dump(mode="python")
        blocking_reasons = (
            tuple(review.get("blocking_reasons", ()) or ())
            if isinstance(review, dict)
            else ()
        )
        if (
            getattr(item, "customs_value", None) is not None
            and str(getattr(item, "currency", "") or "").strip()
            and str(getattr(item, "valuation_method_used", "") or "").strip()
            and not blocking_reasons
            and not tuple(getattr(item, "valuation_review_required_assumptions", ()) or ())
        ):
            return []
    if readiness is None:
        return [
            _blocker(
                f"{domain}.not_checked",
                f"{domain.capitalize()} readiness has not been checked for this line.",
                field_keys=[f"{domain}.finality"],
                affected_line_ids=[line_id],
            )
        ]
    return _domain_readiness_blockers(readiness, line_id=line_id)


def _domain_readiness_blockers(readiness: object, *, line_id: str) -> list[ActionBlocker]:
    domain = str(getattr(readiness, "domain", "domain"))
    finality = str(getattr(readiness, "finality", "not_checked"))
    reasons = list(getattr(readiness, "blocking_reasons", ()) or ())
    required = list(getattr(readiness, "required_evidence", ()) or ())
    if finality == "final" and not reasons and not required:
        return []
    message = reasons[0] if reasons else f"{domain.capitalize()} is not final for this line."
    return [
        _blocker(
            f"{domain}.not_ready",
            str(message),
            field_keys=[str(getattr(readiness, "field_key", f"{domain}.finality"))],
            affected_line_ids=[line_id],
        )
    ]


def _only_pending_classification_confirmation(readiness: object) -> bool:
    """Return whether the sole classification gate is the action itself."""

    if str(getattr(readiness, "domain", "")) != "classification":
        return False
    reasons = {str(value).strip() for value in getattr(readiness, "blocking_reasons", ())}
    evidence = {str(value).strip() for value in getattr(readiness, "required_evidence", ())}
    return (
        str(getattr(readiness, "finality", "")) == "requires_review"
        and reasons
        == {"Classification candidate confirmation is required before declaration filing."}
        and evidence == {"classification_candidate_confirmation"}
    )


def _declaration_approval_blockers(job: BatchJob) -> list[ActionBlocker]:
    resolution = getattr(job, "declaration_completeness_resolution", None)
    if resolution is None:
        return [
            _blocker(
                "declaration.completeness_not_checked",
                "Aggregate declaration readiness has not been calculated for the current snapshot.",
                field_keys=["declaration.approval"],
            )
        ]
    if bool(getattr(resolution, "can_approve", False)):
        return []
    blockers: list[ActionBlocker] = []
    for field in tuple(getattr(resolution, "blockers", ()) or ()):
        field_key = str(getattr(field, "field_key", "declaration.approval"))
        line_id = getattr(field, "line_id", None)
        blockers.append(
            _blocker(
                field_key,
                str(getattr(field, "reason", "Declaration approval is blocked.")),
                field_keys=[field_key],
                affected_line_ids=[str(line_id)] if line_id else [],
            )
        )
    return blockers or [
        _blocker(
            "declaration.approval_blocked",
            "Aggregate declaration readiness does not permit approval.",
            field_keys=["declaration.approval"],
        )
    ]


def _bg415a_readiness_blockers(
    job: BatchJob,
    *,
    aggregate: BatchReadinessAggregate | None,
) -> tuple[list[ActionBlocker], list[ActionBlocker]]:
    """Delegate to the current canonical domain-readiness aggregate."""

    aggregate = aggregate or getattr(job, "domain_readiness", None)
    ledger = getattr(job, "packet_snapshot_ledger", None)
    snapshot = getattr(ledger, "current_snapshot", None) if ledger is not None else None
    if aggregate is None or snapshot is None:
        return (
            [
                _blocker(
                    "bg415a.domain_readiness_not_checked",
                    "Current declaration and BG415A readiness must be calculated before snapshot creation.",
                    field_keys=["bg415a.readiness"],
                )
            ],
            [],
        )
    if (
        str(getattr(aggregate, "packet_id", "")) != str(getattr(job, "job_id", ""))
        or str(getattr(aggregate, "input_snapshot_id", "")) != str(getattr(snapshot, "snapshot_id", ""))
        or str(getattr(aggregate, "input_snapshot_sha256", ""))
        != str(getattr(snapshot, "content_sha256", ""))
    ):
        return (
            [
                _blocker(
                    "bg415a.domain_readiness_stale",
                    "Current BG415A readiness belongs to a different packet snapshot.",
                    field_keys=["bg415a.readiness"],
                )
            ],
            [],
        )
    by_dimension = {
        _enum_text(getattr(state, "dimension", "")): state
        for state in tuple(getattr(aggregate, "dimensions", ()) or ())
    }
    mapping = by_dimension.get("bg415a_mapping")
    xsd = by_dimension.get("xsd")
    blockers: list[ActionBlocker] = []
    warnings: list[ActionBlocker] = []
    for dimension, state, allowed_statuses in (
        ("bg415a_mapping", mapping, {"ready", "needs_review"}),
        ("xsd", xsd, {"ready"}),
    ):
        if state is None:
            blockers.append(
                _blocker(
                    f"bg415a.{dimension}_not_checked",
                    f"The {dimension.replace('_', ' ')} readiness check has not run.",
                    field_keys=[f"bg415a.{dimension}"],
                )
            )
            continue
        status = _enum_text(getattr(state, "status", "not_checked"))
        projected = [_readiness_issue_blocker(issue) for issue in tuple(getattr(state, "issues", ()) or ())]
        if status not in allowed_statuses:
            blockers.extend(
                projected
                or [
                    _blocker(
                        f"bg415a.{dimension}_{status or 'not_checked'}",
                        f"The {dimension.replace('_', ' ')} readiness check is not ready.",
                        field_keys=[f"bg415a.{dimension}"],
                    )
                ]
            )
        elif status == "needs_review":
            warnings.extend(projected)
    return blockers, warnings


def _readiness_issue_blocker(issue: object) -> ActionBlocker:
    """Project one canonical readiness issue without source payloads."""

    issue_id = str(getattr(issue, "issue_id", "bg415a.readiness_issue"))
    return _blocker(
        issue_id,
        str(getattr(issue, "reason", "BG415A draft readiness requires review.")),
        source_issue_ids=[issue_id],
        field_keys=[str(value) for value in getattr(issue, "affected_field_ids", ())],
        affected_line_ids=[str(value) for value in getattr(issue, "affected_line_ids", ())],
    )


def _bg415a_approval_acknowledgement_blockers(
    job: BatchJob,
    *,
    actor_id: str | None,
    authorization: Bg415ADownloadAuthorization | None,
) -> list[ActionBlocker]:
    """Fail closed until a snapshot-bound download acknowledgement is available.

    ``Bg415AExportJobState`` intentionally carries only mutable setup state. It
    is not evidence of an immutable snapshot approval or actor-scoped
    acknowledgement, so this projection cannot infer download permission from
    its ``acknowledgement_recorded`` flag.
    """

    ledger = getattr(job, "packet_snapshot_ledger", None)
    snapshot = getattr(ledger, "current_snapshot", None) if ledger is not None else None
    if (
        authorization is not None
        and snapshot is not None
        and actor_id
        and authorization.packet_snapshot_id == str(getattr(snapshot, "snapshot_id", ""))
        and authorization.packet_snapshot_sha256 == str(getattr(snapshot, "content_sha256", ""))
        and authorization.owner_id == str(getattr(job, "owner_id", ""))
        and authorization.tenant_id == str(getattr(job, "tenant_id", ""))
        and authorization.actor_id == actor_id
        and authorization.declaration_approval_snapshot_id == authorization.declaration_snapshot_id
        and authorization.declaration_approval_snapshot_sha256
        == authorization.declaration_snapshot_sha256
        and authorization.acknowledgement_snapshot_id == authorization.declaration_snapshot_id
        and authorization.acknowledgement_snapshot_sha256
        == authorization.declaration_snapshot_sha256
    ):
        return []
    return [
        _blocker(
            "bg415a.approved_snapshot_acknowledgement_not_checked",
            "An exact approved BG415A declaration snapshot and actor-scoped acknowledgement are required before download.",
            field_keys=["bg415a.snapshot", "bg415a.acknowledgement"],
        )
    ]


def _primary_document_ids(bundle: object | None) -> set[str]:
    if bundle is None:
        return set()
    values = [
        getattr(bundle, "primary_goods_document", None),
        getattr(bundle, "primary_goods_document_id", None),
    ]
    identifiers: set[str] = set()
    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip():
                identifiers.add(value.strip().casefold())
            continue
        for attribute in ("document_id", "segment_id", "filename", "parent_filename"):
            candidate = getattr(value, attribute, None)
            if candidate and str(candidate).strip():
                identifiers.add(str(candidate).strip().casefold())
    return identifiers


def _issue_severity(issue: object) -> str:
    return str(getattr(getattr(issue, "severity", None), "value", getattr(issue, "severity", ""))).lower()


def _is_later_domain_issue(issue: object, *, primary_ids: set[str]) -> bool:
    issue_id = str(getattr(issue, "issue_id", "")).casefold()
    field_key = str(getattr(issue, "field_key", "")).casefold()
    document = str(getattr(issue, "document", "")).strip().casefold()
    if document and document in primary_ids:
        return False
    if _matches_known_issue_mapping(issue_id, field_key, _DEFERRED_VALIDATION_ISSUE_MAPPINGS):
        return True
    return bool(
        document
        and _matches_known_issue_mapping(issue_id, field_key, _SUPPORTING_OCR_ISSUE_MAPPINGS)
    )


def _matches_known_issue_mapping(
    issue_id: str,
    field_key: str,
    mappings: tuple[tuple[str, str], ...],
) -> bool:
    """Return true only for one explicitly reviewed validation issue shape."""

    return any(
        field_key == expected_field
        and (issue_id == expected_issue or issue_id.startswith(expected_issue))
        for expected_issue, expected_field in mappings
    )


def _validation_issue_blocker(issue: object) -> ActionBlocker:
    issue_id = str(getattr(issue, "issue_id", "document_validation.unknown_blocker"))
    field_key = str(getattr(issue, "field_key", ""))
    document = str(getattr(issue, "document", ""))
    return _blocker(
        issue_id,
        str(getattr(issue, "message", "Document validation contains a blocking issue.")),
        source_issue_ids=[issue_id],
        field_keys=[field_key] if field_key else [],
        affected_line_ids=[document] if document else [],
    )


def _blocker(
    reason_code: str,
    message: str,
    *,
    source_issue_ids: list[str] | None = None,
    field_keys: list[str] | None = None,
    affected_line_ids: list[str] | None = None,
) -> ActionBlocker:
    return ActionBlocker(
        reason_code=reason_code,
        message=message,
        source_issue_ids=_unique(source_issue_ids or []),
        field_keys=_unique(field_keys or []),
        affected_line_ids=_unique(affected_line_ids or []),
    )


def _ordered(values: list[ActionBlocker]) -> list[ActionBlocker]:
    unique: dict[tuple[object, ...], ActionBlocker] = {}
    for value in values:
        key = (
            value.reason_code,
            value.message,
            tuple(value.source_issue_ids),
            tuple(value.field_keys),
            tuple(value.affected_line_ids),
        )
        unique[key] = value
    return sorted(
        unique.values(),
        key=lambda item: (
            item.reason_code,
            item.affected_line_ids[0] if item.affected_line_ids else "",
            item.source_issue_ids[0] if item.source_issue_ids else "",
        ),
    )


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _enum_text(value: object) -> str:
    """Return the stable value of an enum-like readiness field."""

    return str(getattr(value, "value", value)).rsplit(".", 1)[-1].lower()
