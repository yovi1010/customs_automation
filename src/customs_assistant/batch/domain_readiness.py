"""Canonical, snapshot-bound readiness contract for batch workflows."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from collections.abc import Iterable

    from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot
    from customs_assistant.batch.models import BatchJob


class ReadinessStatus(StrEnum):
    """Uniform status emitted by every readiness dimension."""

    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"
    NOT_CHECKED = "not_checked"


class ReadinessDimension(StrEnum):
    """Checks required for the complete packet-to-declaration workflow."""

    EXTRACTION = "extraction"
    TRIAGE_SEGMENTATION = "triage_segmentation"
    PACKET_COMPLETENESS = "packet_completeness"
    REVIEW = "review"
    DECLARATION_LINES = "declaration_lines"
    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    DUTY = "duty"
    TARIC_NTM = "taric_ntm"
    BG415A_MAPPING = "bg415a_mapping"
    XSD = "xsd"
    EXTERNAL_BUSINESS_RULES = "external_business_rules"


class ReadinessSeverity(StrEnum):
    """Impact of one readiness issue."""

    INFO = "info"
    REVIEW = "review"
    BLOCKING = "blocking"


class BlockingScope(StrEnum):
    """Workflow surface prevented by an unresolved issue."""

    DOMAIN = "domain"
    LINE = "line"
    DECLARATION = "declaration"
    XML_EXPORT = "xml_export"
    SUBMISSION = "submission"


class DeclarationDownloadMode(StrEnum):
    """Explicit product mode selected for a declaration download."""

    REVIEW_DRAFT = "review_draft"
    DECLARATION_READY = "declaration_ready"


class _ReadinessModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReadinessIssue(_ReadinessModel):
    """Stable, lossless reviewer issue shared by all readiness consumers."""

    issue_id: str
    dimension: ReadinessDimension
    severity: ReadinessSeverity
    blocking_scope: BlockingScope = BlockingScope.DOMAIN
    reason: str
    reviewer_action: str = ""
    affected_entity_ids: tuple[str, ...] = ()
    affected_field_ids: tuple[str, ...] = ()
    affected_line_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()


class DomainReadinessState(_ReadinessModel):
    """Result of one domain check against one immutable packet snapshot."""

    dimension: ReadinessDimension
    status: ReadinessStatus
    check_version: str
    input_snapshot_id: str
    input_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    issues: tuple[ReadinessIssue, ...] = ()

    @model_validator(mode="after")
    def enforce_issue_status(self) -> DomainReadinessState:
        if any(item.dimension != self.dimension for item in self.issues):
            raise ValueError("readiness issue dimension does not match its state")
        if (
            any(item.severity is ReadinessSeverity.BLOCKING for item in self.issues)
            and self.status is not ReadinessStatus.BLOCKED
        ):
            raise ValueError("blocking issues require blocked readiness")
        if (
            any(item.severity is ReadinessSeverity.REVIEW for item in self.issues)
            and self.status is ReadinessStatus.READY
        ):
            raise ValueError("review issues cannot produce ready readiness")
        return self


class DeclarationDownloadReadiness(_ReadinessModel):
    """Download gate that leaves every canonical domain state unchanged."""

    mode: DeclarationDownloadMode
    can_download: bool
    acknowledged: bool = False
    requires_acknowledgement: bool = False
    incomplete_dimensions: tuple[ReadinessDimension, ...] = ()
    blocking_dimensions: tuple[ReadinessDimension, ...] = ()


class BatchReadinessAggregate(_ReadinessModel):
    """Complete canonical readiness response for one reviewed snapshot."""

    schema_version: str = "batch_domain_readiness.v1"
    readiness_version: str
    packet_id: str
    input_snapshot_id: str
    input_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: ReadinessStatus
    dimensions: tuple[DomainReadinessState, ...]
    issues: tuple[ReadinessIssue, ...]

    def state_for(self, dimension: ReadinessDimension) -> DomainReadinessState:
        """Return the state for a required dimension."""
        return next(item for item in self.dimensions if item.dimension is dimension)

    def permits(self, required: Iterable[ReadinessDimension]) -> bool:
        """Return true only when every required check explicitly passed."""
        return all(self.state_for(item).status is ReadinessStatus.READY for item in required)

    def download_readiness(
        self,
        mode: DeclarationDownloadMode,
        *,
        acknowledged: bool = False,
    ) -> DeclarationDownloadReadiness:
        """Return an explicit review-draft or declaration-ready download gate."""

        incomplete = tuple(state.dimension for state in self.dimensions if state.status is not ReadinessStatus.READY)
        if mode is DeclarationDownloadMode.DECLARATION_READY:
            return DeclarationDownloadReadiness(
                mode=mode,
                can_download=not incomplete,
                acknowledged=acknowledged,
                incomplete_dimensions=incomplete,
                blocking_dimensions=incomplete,
            )

        mapping = self.state_for(ReadinessDimension.BG415A_MAPPING)
        xsd = self.state_for(ReadinessDimension.XSD)
        blocking = tuple(
            dimension
            for dimension, allowed in (
                (
                    ReadinessDimension.BG415A_MAPPING,
                    mapping.status in {ReadinessStatus.READY, ReadinessStatus.NEEDS_REVIEW},
                ),
                (ReadinessDimension.XSD, xsd.status is ReadinessStatus.READY),
            )
            if not allowed
        )
        requires_acknowledgement = bool(incomplete)
        return DeclarationDownloadReadiness(
            mode=mode,
            can_download=not blocking and (acknowledged or not requires_acknowledgement),
            acknowledged=acknowledged,
            requires_acknowledgement=requires_acknowledgement,
            incomplete_dimensions=incomplete,
            blocking_dimensions=blocking,
        )


def build_readiness_aggregate(
    *,
    packet_id: str,
    snapshot_id: str,
    snapshot_sha256: str,
    states: Iterable[DomainReadinessState],
    readiness_version: str = "batch_domain_readiness.v1",
) -> BatchReadinessAggregate:
    """Build a deterministic, fail-closed aggregate with every dimension present."""
    grouped: dict[ReadinessDimension, list[DomainReadinessState]] = {}
    for state in states:
        grouped.setdefault(state.dimension, []).append(state)
    normalized: list[DomainReadinessState] = []
    for dimension in ReadinessDimension:
        candidates = grouped.get(dimension, [])
        if not candidates:
            state = DomainReadinessState(
                dimension=dimension,
                status=ReadinessStatus.NOT_CHECKED,
                check_version="not_checked",
                input_snapshot_id=snapshot_id,
                input_snapshot_sha256=snapshot_sha256,
            )
        elif any(
            item.input_snapshot_id != snapshot_id or item.input_snapshot_sha256 != snapshot_sha256
            for item in candidates
        ):
            issue = ReadinessIssue(
                issue_id=f"readiness.stale.{dimension.value}",
                dimension=dimension,
                severity=ReadinessSeverity.REVIEW,
                reason="Readiness was computed from a different packet snapshot.",
                reviewer_action="Rerun this check against the current reviewed snapshot.",
            )
            state = DomainReadinessState(
                dimension=dimension,
                status=ReadinessStatus.NOT_CHECKED,
                check_version="+".join(sorted({item.check_version for item in candidates})),
                input_snapshot_id=snapshot_id,
                input_snapshot_sha256=snapshot_sha256,
                issues=(issue,),
            )
        else:
            issues_by_id: dict[str, ReadinessIssue] = {}
            for candidate in candidates:
                for issue in candidate.issues:
                    existing = issues_by_id.get(issue.issue_id)
                    if existing is not None and existing != issue:
                        raise ValueError(f"conflicting readiness issue ID: {issue.issue_id}")
                    issues_by_id[issue.issue_id] = issue
            state = DomainReadinessState(
                dimension=dimension,
                status=_aggregate_status(item.status for item in candidates),
                check_version="+".join(sorted({item.check_version for item in candidates})),
                input_snapshot_id=snapshot_id,
                input_snapshot_sha256=snapshot_sha256,
                issues=tuple(sorted(issues_by_id.values(), key=_issue_key)),
            )
        normalized.append(state)
    ordered = tuple(normalized)
    status = _aggregate_status(item.status for item in ordered)
    issues = tuple(sorted((issue for item in ordered for issue in item.issues), key=_issue_key))
    return BatchReadinessAggregate(
        readiness_version=readiness_version,
        packet_id=packet_id,
        input_snapshot_id=snapshot_id,
        input_snapshot_sha256=snapshot_sha256,
        status=status,
        dimensions=ordered,
        issues=issues,
    )


def build_batch_job_readiness(job: BatchJob, snapshot: ReviewedPacketSnapshot) -> BatchReadinessAggregate:
    """Adapt a batch job's existing producers into one snapshot-bound response."""
    snapshot_id = snapshot.snapshot_id
    snapshot_sha256 = snapshot.content_sha256
    states: list[DomainReadinessState] = []
    bundle = job.document_bundle
    if bundle is not None:
        states.extend(
            adapt_document_bundle(
                bundle,
                snapshot_id=snapshot_id,
                snapshot_sha256=snapshot_sha256,
            )
        )
    validation = job.document_validation_report
    if validation is not None:
        states.append(adapt_document_validation(validation, snapshot_id=snapshot_id, snapshot_sha256=snapshot_sha256))
    queue = job.packet_review_queue
    if queue is not None:
        states.append(adapt_review_queue(queue, snapshot_id=snapshot_id, snapshot_sha256=snapshot_sha256))
    line_set_integrity = job.line_set_integrity
    if line_set_integrity is not None:
        states.append(
            adapt_line_set_integrity(
                line_set_integrity,
                snapshot_id=snapshot_id,
                snapshot_sha256=snapshot_sha256,
            )
        )
    completeness = job.declaration_completeness_resolution
    if completeness is not None:
        states.append(
            adapt_declaration_completeness(completeness, snapshot_id=snapshot_id, snapshot_sha256=snapshot_sha256)
        )
    for item in job.items:
        filing = getattr(item, "filing_readiness", None)
        if filing is not None:
            states.extend(
                adapt_filing_domains(
                    filing,
                    line_id=item.line_id or str(item.line_number),
                    snapshot_id=snapshot_id,
                    snapshot_sha256=snapshot_sha256,
                )
            )
    states.append(
        adapt_duty(
            job.items,
            valuation_worksheet=job.declaration_valuation_worksheet,
            snapshot_id=snapshot_id,
            snapshot_sha256=snapshot_sha256,
        )
    )
    states.append(
        adapt_taric_groups(
            job.declaration_group_taric_statuses,
            snapshot_id=snapshot_id,
            snapshot_sha256=snapshot_sha256,
        )
    )
    aggregate = build_readiness_aggregate(
        packet_id=snapshot.packet_id,
        snapshot_id=snapshot_id,
        snapshot_sha256=snapshot_sha256,
        states=states,
    )
    return _apply_authoritative_reviewer_state(job, aggregate)


def _apply_authoritative_reviewer_state(
    job: BatchJob,
    aggregate: BatchReadinessAggregate,
) -> BatchReadinessAggregate:
    """Overlay exact reviewer approvals onto stale producer readiness.

    Domain confirmations are bound to the immutable current packet snapshot.
    They therefore supersede only the review requirement for that domain; they
    never turn missing values, missing line provenance, or failed checks into
    success.
    """

    from customs_assistant.batch.domain_confirmation_models import (
        DomainConfirmationDomain,
    )

    replacements: list[DomainReadinessState] = []
    ledger = getattr(job, "packet_snapshot_ledger", None)
    approval = getattr(ledger, "active_approval", None) if ledger is not None else None
    packet_is_approved = bool(
        approval is not None
        and not bool(getattr(approval, "superseded", False))
        and str(getattr(approval, "snapshot_id", "")) == aggregate.input_snapshot_id
        and str(getattr(approval, "snapshot_sha256", ""))
        == aggregate.input_snapshot_sha256
        and str(getattr(approval, "packet_id", "")) == aggregate.packet_id
        and str(getattr(approval, "owner_id", "")) == str(getattr(job, "owner_id", ""))
    )
    if packet_is_approved:
        for dimension in (
            ReadinessDimension.PACKET_COMPLETENESS,
            ReadinessDimension.REVIEW,
        ):
            replacements.append(
                _state(
                    dimension,
                    ReadinessStatus.READY,
                    (),
                    aggregate.input_snapshot_id,
                    aggregate.input_snapshot_sha256,
                    "exact_packet_approval.v1",
                )
            )

    line_ids = {
        str(getattr(item, "line_id", "") or "")
        for item in getattr(job, "items", ())
        if str(getattr(item, "line_id", "") or "")
    }
    confirmed_dimensions: set[ReadinessDimension] = set()
    for domain, dimension in (
        (DomainConfirmationDomain.CLASSIFICATION, ReadinessDimension.CLASSIFICATION),
        (DomainConfirmationDomain.ORIGIN, ReadinessDimension.ORIGIN),
        (DomainConfirmationDomain.VALUATION, ReadinessDimension.VALUATION),
    ):
        confirmed_lines = {
            record.line_id
            for record in getattr(job, "domain_confirmations", ())
            if record.domain is domain
            and record.source_snapshot_id == aggregate.input_snapshot_id
            and record.source_snapshot_sha256 == aggregate.input_snapshot_sha256
            and record.invalidated_at is None
        }
        if line_ids and line_ids <= confirmed_lines:
            confirmed_dimensions.add(dimension)
            replacements.append(
                _state(
                    dimension,
                    ReadinessStatus.READY,
                    (),
                    aggregate.input_snapshot_id,
                    aggregate.input_snapshot_sha256,
                    "exact_domain_confirmation.v1",
                )
            )

    manual_taric_complete = bool(getattr(job, "items", ())) and all(
        getattr(item, "duty_rate_override", None) is not None
        and getattr(item, "duty_amount", None) is not None
        and getattr(getattr(item, "duty_treatment_result", None), "status", None)
        == "selected"
        and not bool(
            getattr(getattr(item, "duty_treatment_result", None), "review_required", True)
        )
        and not item.missing_regulatory_review_fields()
        for item in job.items
    )
    if manual_taric_complete:
        for dimension in (ReadinessDimension.DUTY, ReadinessDimension.TARIC_NTM):
            replacements.append(
                _state(
                    dimension,
                    ReadinessStatus.READY,
                    (),
                    aggregate.input_snapshot_id,
                    aggregate.input_snapshot_sha256,
                    "reviewer_duty_treatment.v1",
                )
            )

    required_confirmations = {
        ReadinessDimension.CLASSIFICATION,
        ReadinessDimension.ORIGIN,
        ReadinessDimension.VALUATION,
    }
    declaration_state = aggregate.state_for(ReadinessDimension.DECLARATION_LINES)
    confirmation_owned_fields = (
        "classification.",
        "origin.",
        "taric.",
        "valuation.",
        "shipment.valuation",
    )
    declaration_residue_is_review_owned = bool(declaration_state.issues) and all(
        issue.affected_field_ids
        and all(
            any(field.startswith(prefix) for prefix in confirmation_owned_fields)
            for field in issue.affected_field_ids
        )
        for issue in declaration_state.issues
    )
    if (
        packet_is_approved
        and required_confirmations <= confirmed_dimensions
        and manual_taric_complete
        and declaration_residue_is_review_owned
    ):
        replacements.append(
            _state(
                ReadinessDimension.DECLARATION_LINES,
                ReadinessStatus.READY,
                (),
                aggregate.input_snapshot_id,
                aggregate.input_snapshot_sha256,
                "exact_domain_confirmation.v1",
            )
        )

    return replace_readiness_states(aggregate, replacements) if replacements else aggregate


def replace_readiness_states(
    aggregate: BatchReadinessAggregate,
    replacements: Iterable[DomainReadinessState],
) -> BatchReadinessAggregate:
    """Replace only named dimensions while preserving every other domain state."""

    by_dimension = {state.dimension: state for state in aggregate.dimensions}
    for state in replacements:
        by_dimension[state.dimension] = state
    return build_readiness_aggregate(
        packet_id=aggregate.packet_id,
        snapshot_id=aggregate.input_snapshot_id,
        snapshot_sha256=aggregate.input_snapshot_sha256,
        states=by_dimension.values(),
        readiness_version=aggregate.readiness_version,
    )


def preserve_current_snapshot_readiness(
    computed: BatchReadinessAggregate,
    prior: BatchReadinessAggregate | None,
) -> BatchReadinessAggregate:
    """Retain exact prior state only where a fresh producer has no result.

    Snapshot-bound reviewer approvals remain valid across a read-only projection
    of the same immutable packet.  They must not, however, override a fresh
    readiness result or any fresh issue emitted by a producer.
    """

    if prior is None or (
        prior.packet_id != computed.packet_id
        or prior.input_snapshot_id != computed.input_snapshot_id
        or prior.input_snapshot_sha256 != computed.input_snapshot_sha256
    ):
        return computed
    prior_by_dimension = {state.dimension: state for state in prior.dimensions}
    replacements = (
        prior_state
        for state in computed.dimensions
        if state.status is ReadinessStatus.NOT_CHECKED
        and not state.issues
        and (prior_state := prior_by_dimension.get(state.dimension)) is not None
        and prior_state.status is not ReadinessStatus.NOT_CHECKED
    )
    return replace_readiness_states(computed, replacements)


def adapt_document_bundle(
    bundle: object,
    *,
    snapshot_id: str,
    snapshot_sha256: str,
) -> tuple[DomainReadinessState, DomainReadinessState]:
    """Adapt extraction quality and triage/segmentation from a document bundle."""

    documents = tuple(getattr(bundle, "documents", ()) or ())
    extraction_issues: list[ReadinessIssue] = []
    triage_issues: list[ReadinessIssue] = []
    for index, document in enumerate(documents, start=1):
        document_id = str(
            getattr(document, "document_id", "")
            or getattr(document, "segment_id", "")
            or f"document-{index}"
        )
        quality_warnings = tuple(getattr(document, "quality_warnings", ()) or ())
        if quality_warnings:
            extraction_issues.append(
                ReadinessIssue(
                    issue_id=f"extraction.quality.{document_id}",
                    dimension=ReadinessDimension.EXTRACTION,
                    severity=ReadinessSeverity.REVIEW,
                    reason="; ".join(str(item) for item in quality_warnings),
                    reviewer_action="Review OCR text and source-page evidence.",
                    affected_entity_ids=(document_id,),
                )
            )
        document_type = str(
            getattr(getattr(document, "document_type", None), "value", getattr(document, "document_type", ""))
        )
        role = str(getattr(getattr(document, "role", None), "value", getattr(document, "role", "")))
        disagreement = tuple(getattr(document, "triage_disagreement_scope", ()) or ())
        if document_type in {"", "unknown", "other"} or role in {"", "unknown"} or disagreement:
            triage_issues.append(
                ReadinessIssue(
                    issue_id=f"triage.review.{document_id}",
                    dimension=ReadinessDimension.TRIAGE_SEGMENTATION,
                    severity=ReadinessSeverity.REVIEW,
                    reason=(
                        "Document family or legal role requires reviewer confirmation."
                        if not disagreement
                        else "Document triage has a material deterministic/LLM disagreement."
                    ),
                    reviewer_action="Confirm the document family, role, and page segmentation.",
                    affected_entity_ids=(document_id,),
                )
            )
    extraction_status = (
        _status_from_issues(tuple(extraction_issues), checked=True) if documents else ReadinessStatus.NOT_CHECKED
    )
    triage_status = (
        _status_from_issues(tuple(triage_issues), checked=True) if documents else ReadinessStatus.NOT_CHECKED
    )
    return (
        _state(
            ReadinessDimension.EXTRACTION,
            extraction_status,
            tuple(extraction_issues),
            snapshot_id,
            snapshot_sha256,
            "document_bundle_extraction.v1",
        ),
        _state(
            ReadinessDimension.TRIAGE_SEGMENTATION,
            triage_status,
            tuple(triage_issues),
            snapshot_id,
            snapshot_sha256,
            "document_bundle_triage.v1",
        ),
    )


def adapt_duty(
    items: Iterable[object],
    *,
    valuation_worksheet: object | None,
    snapshot_id: str,
    snapshot_sha256: str,
) -> DomainReadinessState:
    """Adapt line duty calculation without conflating it with valuation readiness."""

    worksheet_lines = {
        str(getattr(line, "line_id", "")): line for line in (getattr(valuation_worksheet, "lines", ()) or ())
    }
    statuses: list[ReadinessStatus] = []
    issues: list[ReadinessIssue] = []
    for index, item in enumerate(items, start=1):
        line_id = str(getattr(item, "line_id", None) or getattr(item, "line_number", index))
        worksheet_line = worksheet_lines.get(line_id)
        duty = getattr(worksheet_line, "duty", None)
        worksheet_status = str(getattr(duty, "status", ""))
        duty_rate = getattr(duty, "duty_rate", None)
        duty_amount = getattr(duty, "duty_amount", None)
        treatment = getattr(item, "duty_treatment_result", None)
        treatment_status = str(getattr(treatment, "status", ""))
        calculated = (
            (worksheet_status == "calculated" and duty_rate is not None and duty_amount is not None)
            or (
                treatment_status == "selected"
                and getattr(treatment, "duty_rate", None) is not None
                and getattr(treatment, "duty_amount", None) is not None
            )
            or (getattr(item, "duty_rate", None) is not None and getattr(item, "duty_amount", None) is not None)
        )
        if calculated:
            statuses.append(ReadinessStatus.READY)
            continue
        manual_required = worksheet_status == "manual_required" or bool(
            getattr(item, "duty_treatment_review_required", False)
        )
        status = ReadinessStatus.BLOCKED if manual_required else ReadinessStatus.NOT_CHECKED
        severity = ReadinessSeverity.BLOCKING if manual_required else ReadinessSeverity.REVIEW
        statuses.append(status)
        issues.append(
            ReadinessIssue(
                issue_id=f"duty.{line_id}.{'manual_required' if manual_required else 'not_checked'}",
                dimension=ReadinessDimension.DUTY,
                severity=severity,
                blocking_scope=BlockingScope.LINE,
                reason=(
                    "Duty requires manual calculation or treatment review."
                    if manual_required
                    else "Duty rate and amount have not been determined."
                ),
                reviewer_action="Resolve the TARIC duty measure and calculate duty for this line.",
                affected_line_ids=(line_id,),
            )
        )
    status = _aggregate_status(statuses) if statuses else ReadinessStatus.NOT_CHECKED
    return _state(
        ReadinessDimension.DUTY,
        status,
        tuple(issues),
        snapshot_id,
        snapshot_sha256,
        "duty_calculation.v1",
    )


def adapt_document_validation(report: object, *, snapshot_id: str, snapshot_sha256: str) -> DomainReadinessState:
    """Adapt the existing document validation report without rerunning validation."""
    issues = tuple(_validation_issue(item) for item in getattr(report, "issues", ()))
    raw = str(getattr(getattr(report, "status", None), "value", getattr(report, "status", "")))
    status = {
        "pass": ReadinessStatus.READY,
        "review_required": ReadinessStatus.NEEDS_REVIEW,
        "blocked": ReadinessStatus.BLOCKED,
    }.get(raw, ReadinessStatus.NOT_CHECKED)
    return _state(
        ReadinessDimension.PACKET_COMPLETENESS, status, issues, snapshot_id, snapshot_sha256, "document_validation.v1"
    )


def adapt_review_queue(queue: object, *, snapshot_id: str, snapshot_sha256: str) -> DomainReadinessState:
    """Adapt open review queue items, ignoring resolved workflow history."""
    open_items = [item for item in getattr(queue, "items", ()) if getattr(item, "status", "open") == "open"]
    issues = tuple(_queue_issue(item) for item in open_items)
    status = _status_from_issues(issues, checked=True)
    return _state(ReadinessDimension.REVIEW, status, issues, snapshot_id, snapshot_sha256, "review_queue.v1")


def adapt_line_set_integrity(
    report: object,
    *,
    snapshot_id: str,
    snapshot_sha256: str,
) -> DomainReadinessState:
    """Adapt the cross-stage source-line reconciliation gate."""

    issues = tuple(
        ReadinessIssue(
            issue_id=str(issue.issue_id),
            dimension=ReadinessDimension.DECLARATION_LINES,
            severity=(
                ReadinessSeverity.BLOCKING
                if str(issue.severity) == "blocking"
                else ReadinessSeverity.REVIEW
            ),
            blocking_scope=BlockingScope.DECLARATION,
            reason=str(issue.reason),
            reviewer_action=str(issue.reviewer_action),
            affected_line_ids=tuple(str(value) for value in issue.affected_source_line_ids),
        )
        for issue in getattr(report, "issues", ())
    )
    raw_status = str(getattr(getattr(report, "status", None), "value", getattr(report, "status", "")))
    status = {
        "ready": ReadinessStatus.READY,
        "blocked": ReadinessStatus.BLOCKED,
        "not_checked": ReadinessStatus.NOT_CHECKED,
    }.get(raw_status, ReadinessStatus.NOT_CHECKED)
    return _state(
        ReadinessDimension.DECLARATION_LINES,
        status,
        issues,
        snapshot_id,
        snapshot_sha256,
        "line_set_integrity.v1",
    )


def adapt_filing_domains(
    filing: object,
    *,
    line_id: str,
    snapshot_id: str,
    snapshot_sha256: str,
) -> tuple[DomainReadinessState, ...]:
    """Adapt legacy line filing domains while retaining decision lineage."""
    mapping = {
        "classification": ReadinessDimension.CLASSIFICATION,
        "origin": ReadinessDimension.ORIGIN,
        "valuation": ReadinessDimension.VALUATION,
        "regulatory": ReadinessDimension.TARIC_NTM,
    }
    states = []
    for domain in getattr(filing, "domains", ()):
        dimension = mapping.get(str(getattr(domain, "domain", "")))
        if dimension is None:
            continue
        finality = str(getattr(domain, "finality", ""))
        reasons = tuple(getattr(domain, "blocking_reasons", ()))
        required = tuple(getattr(domain, "required_evidence", ()))
        severity = ReadinessSeverity.BLOCKING if finality in {"blocked", "requires_input"} else ReadinessSeverity.REVIEW
        issues = tuple(
            ReadinessIssue(
                issue_id=f"filing.{dimension.value}.{line_id}.{index}",
                dimension=dimension,
                severity=severity,
                reason=str(reason),
                reviewer_action=str(required[index]) if index < len(required) else "",
                affected_line_ids=(line_id,),
                evidence_ids=((str(domain.decision_id),) if getattr(domain, "decision_id", None) else ()),
            )
            for index, reason in enumerate(reasons or required)
        )
        status = (
            ReadinessStatus.READY
            if finality == "final" and not issues
            else (ReadinessStatus.BLOCKED if severity is ReadinessSeverity.BLOCKING else ReadinessStatus.NEEDS_REVIEW)
        )
        states.append(_state(dimension, status, issues, snapshot_id, snapshot_sha256, "filing_readiness.v1"))
    return tuple(states)


def adapt_declaration_completeness(
    resolution: object, *, snapshot_id: str, snapshot_sha256: str
) -> DomainReadinessState:
    """Adapt declaration completeness blockers with field and line identity."""
    fields = [*getattr(resolution, "shipment_fields", ())]
    for line in getattr(resolution, "lines", ()):
        fields.extend(getattr(line, "fields", ()))
    issues = []
    has_not_checked = False
    for field in fields:
        raw = str(getattr(getattr(field, "status", None), "value", getattr(field, "status", "")))
        if raw == "not_checked":
            has_not_checked = True
        if not getattr(field, "blocking", False) and raw not in {"not_checked", "conflicting"}:
            continue
        severity = (
            ReadinessSeverity.BLOCKING
            if getattr(field, "blocking", False) and raw != "not_checked"
            else ReadinessSeverity.REVIEW
        )
        issues.append(
            ReadinessIssue(
                issue_id=f"completeness.{getattr(field, 'line_id', None) or 'shipment'}.{getattr(field, 'field_key', 'unknown')}",
                dimension=ReadinessDimension.DECLARATION_LINES,
                severity=severity,
                blocking_scope=BlockingScope.DECLARATION,
                reason=str(getattr(field, "reason", "")),
                reviewer_action=str(getattr(field, "follow_up_question", "") or ""),
                affected_field_ids=(str(getattr(field, "field_key", "")),),
                affected_line_ids=((str(field.line_id),) if getattr(field, "line_id", None) else ()),
                evidence_ids=tuple(str(item) for item in getattr(field, "evidence_refs", ())),
            )
        )
    status = (
        ReadinessStatus.NOT_CHECKED
        if has_not_checked and not any(i.severity is ReadinessSeverity.BLOCKING for i in issues)
        else _status_from_issues(tuple(issues), checked=True)
    )
    return _state(
        ReadinessDimension.DECLARATION_LINES,
        status,
        tuple(issues),
        snapshot_id,
        snapshot_sha256,
        "declaration_completeness.v1",
    )


def adapt_taric_groups(groups: Iterable[object], *, snapshot_id: str, snapshot_sha256: str) -> DomainReadinessState:
    """Adapt group TARIC/NTM status and preserve actions and member lines."""
    statuses = []
    issues = []
    for group in groups:
        raw = str(getattr(getattr(group, "status", None), "value", getattr(group, "status", "not_checked")))
        statuses.append(
            {
                "checked_no_issues": ReadinessStatus.READY,
                "needs_review": ReadinessStatus.NEEDS_REVIEW,
                "blocked": ReadinessStatus.BLOCKED,
            }.get(raw, ReadinessStatus.NOT_CHECKED)
        )
        for action in getattr(group, "review_actions", ()):
            issues.append(
                ReadinessIssue(
                    issue_id=str(getattr(action, "action_id", f"taric.{len(issues)}")),
                    dimension=ReadinessDimension.TARIC_NTM,
                    severity=ReadinessSeverity.BLOCKING
                    if getattr(action, "blocking", False)
                    else ReadinessSeverity.REVIEW,
                    reason=str(getattr(action, "reason", "")),
                    reviewer_action=str(getattr(action, "label", "")),
                    affected_entity_ids=(str(getattr(group, "group_id", "")),),
                    affected_line_ids=tuple(str(item) for item in getattr(group, "member_line_ids", ())),
                    evidence_ids=((str(action.citation),) if getattr(action, "citation", None) else ()),
                )
            )
    status = _aggregate_status(statuses) if statuses else ReadinessStatus.NOT_CHECKED
    if any(i.severity is ReadinessSeverity.BLOCKING for i in issues):
        status = ReadinessStatus.BLOCKED
    return _state(ReadinessDimension.TARIC_NTM, status, tuple(issues), snapshot_id, snapshot_sha256, "taric_group.v1")


def adapt_bg415a(
    readiness: object,
    *,
    snapshot_id: str,
    snapshot_sha256: str,
    xsd_validation: object | None = None,
) -> tuple[DomainReadinessState, ...]:
    """Split BG415A mapping from XSD and external not-checked checks."""
    issues = tuple(
        ReadinessIssue(
            issue_id=str(item.issue_id),
            dimension=ReadinessDimension.BG415A_MAPPING,
            severity=ReadinessSeverity.BLOCKING
            if str(getattr(item.severity, "value", item.severity)) == "blocking"
            else ReadinessSeverity.REVIEW,
            blocking_scope=BlockingScope.XML_EXPORT,
            reason=str(item.message),
            reviewer_action=str(item.suggested_reviewer_action),
            affected_field_ids=(str(item.field_path),),
            affected_line_ids=((str(item.line_id),) if item.line_id else ()),
            evidence_ids=tuple(str(value) for value in item.source_provenance),
        )
        for item in getattr(readiness, "issues", ())
    )
    raw = str(getattr(getattr(readiness, "status", None), "value", getattr(readiness, "status", "")))
    mapping_status = {
        "ready_for_draft_export": ReadinessStatus.READY,
        "needs_review": ReadinessStatus.NEEDS_REVIEW,
        "blocked": ReadinessStatus.BLOCKED,
    }.get(raw, ReadinessStatus.NOT_CHECKED)
    xsd_issues = tuple(
        ReadinessIssue(
            issue_id=f"bg415a.xsd.{index}",
            dimension=ReadinessDimension.XSD,
            severity=ReadinessSeverity.BLOCKING,
            blocking_scope=BlockingScope.XML_EXPORT,
            reason=str(getattr(item, "message", item)),
            reviewer_action="Correct the XML mapping and validate again against the active XSD.",
        )
        for index, item in enumerate(getattr(xsd_validation, "errors", ()) or ())
    )
    xsd_status = (
        ReadinessStatus.NOT_CHECKED
        if xsd_validation is None
        else (ReadinessStatus.READY if bool(getattr(xsd_validation, "valid", False)) else ReadinessStatus.BLOCKED)
    )
    return (
        _state(
            ReadinessDimension.BG415A_MAPPING,
            mapping_status,
            issues,
            snapshot_id,
            snapshot_sha256,
            "bg415a_readiness.v1",
        ),
        _state(
            ReadinessDimension.XSD,
            xsd_status,
            xsd_issues,
            snapshot_id,
            snapshot_sha256,
            "bg415a_xsd.v1",
        ),
        _state(
            ReadinessDimension.EXTERNAL_BUSINESS_RULES,
            ReadinessStatus.NOT_CHECKED,
            (),
            snapshot_id,
            snapshot_sha256,
            "bg415a_readiness.v1",
        ),
    )


def _state(
    dimension: ReadinessDimension,
    status: ReadinessStatus,
    issues: tuple[ReadinessIssue, ...],
    snapshot_id: str,
    snapshot_sha256: str,
    version: str,
) -> DomainReadinessState:
    return DomainReadinessState(
        dimension=dimension,
        status=status,
        issues=tuple(sorted(issues, key=_issue_key)),
        check_version=version,
        input_snapshot_id=snapshot_id,
        input_snapshot_sha256=snapshot_sha256,
    )


def _validation_issue(item: object) -> ReadinessIssue:
    severity = str(getattr(getattr(item, "severity", None), "value", getattr(item, "severity", "")))
    return ReadinessIssue(
        issue_id=str(item.issue_id),
        dimension=ReadinessDimension.PACKET_COMPLETENESS,
        severity=ReadinessSeverity.BLOCKING
        if severity == "blocking"
        else (ReadinessSeverity.REVIEW if severity == "review_required" else ReadinessSeverity.INFO),
        reason=str(item.message),
        reviewer_action=str(getattr(item, "suggested_action", "")),
        affected_entity_ids=((str(item.document),) if getattr(item, "document", "") else ()),
        affected_field_ids=((str(item.field_key),) if getattr(item, "field_key", "") else ()),
        evidence_ids=tuple(str(value) for value in getattr(item, "evidence_snippets", ())),
    )


def _queue_issue(item: object) -> ReadinessIssue:
    severity = str(getattr(item, "severity", ""))
    refs = getattr(item, "source_references", ())
    return ReadinessIssue(
        issue_id=str(item.issue_id),
        dimension=ReadinessDimension.REVIEW,
        severity=ReadinessSeverity.BLOCKING
        if severity == "blocking"
        else (ReadinessSeverity.REVIEW if severity == "review_required" else ReadinessSeverity.INFO),
        reason=str(item.message),
        reviewer_action=str(getattr(item, "suggested_action", "")),
        affected_entity_ids=tuple(str(value) for value in getattr(item, "affected_documents", ())),
        affected_field_ids=tuple(str(value) for value in getattr(item, "field_keys", ())),
        affected_line_ids=tuple(str(ref.line_id) for ref in refs if getattr(ref, "line_id", "")),
        evidence_ids=tuple(str(value) for value in getattr(item, "evidence_snippets", ())),
    )


def _status_from_issues(issues: tuple[ReadinessIssue, ...], *, checked: bool) -> ReadinessStatus:
    if any(item.severity is ReadinessSeverity.BLOCKING for item in issues):
        return ReadinessStatus.BLOCKED
    if any(item.severity is ReadinessSeverity.REVIEW for item in issues):
        return ReadinessStatus.NEEDS_REVIEW
    return ReadinessStatus.READY if checked else ReadinessStatus.NOT_CHECKED


def _aggregate_status(statuses: Iterable[ReadinessStatus]) -> ReadinessStatus:
    values = set(statuses)
    for status in (
        ReadinessStatus.BLOCKED,
        ReadinessStatus.NEEDS_REVIEW,
        ReadinessStatus.NOT_CHECKED,
        ReadinessStatus.READY,
    ):
        if status in values:
            return status
    return ReadinessStatus.NOT_CHECKED


def _issue_key(item: ReadinessIssue) -> tuple[str, str, str]:
    return (item.dimension.value, item.issue_id, item.reason)


__all__ = [
    "BatchReadinessAggregate",
    "BlockingScope",
    "DeclarationDownloadMode",
    "DeclarationDownloadReadiness",
    "DomainReadinessState",
    "ReadinessDimension",
    "ReadinessIssue",
    "ReadinessSeverity",
    "ReadinessStatus",
    "adapt_bg415a",
    "adapt_declaration_completeness",
    "adapt_document_bundle",
    "adapt_document_validation",
    "adapt_duty",
    "adapt_filing_domains",
    "adapt_line_set_integrity",
    "adapt_review_queue",
    "adapt_taric_groups",
    "build_batch_job_readiness",
    "build_readiness_aggregate",
    "replace_readiness_states",
]
