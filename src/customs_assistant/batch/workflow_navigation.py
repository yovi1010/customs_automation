"""Read-only business-stage navigation for the batch customs workflow."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.batch.action_readiness import (
    ActionBlocker,
    BatchWorkflowAction,
    build_action_readiness,
)
from customs_assistant.batch.customs_decision_table import build_customs_decision_table

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob


class BatchWorkflowStage(StrEnum):
    """Business-facing stages in the batch customs workflow."""

    DOCUMENTS = "documents"
    GOODS = "goods"
    CUSTOMS_DECISIONS = "customs_decisions"
    DECLARATION = "declaration"


class WorkflowStepState(StrEnum):
    """Visual and interaction state for one business workflow step."""

    COMPLETED = "completed"
    ACTIVE = "active"
    ATTENTION = "attention"
    DISABLED = "disabled"


class WorkflowStepperStep(BaseModel):
    """One stage rendered in the four-step workflow navigation."""

    model_config = ConfigDict(extra="forbid")

    stage: BatchWorkflowStage
    state: WorkflowStepState
    enabled: bool


class BatchWorkflowStepper(BaseModel):
    """Read-only strict-gating projection for the workflow stepper."""

    model_config = ConfigDict(extra="forbid")

    steps: list[WorkflowStepperStep]


class WorkflowIssue(BaseModel):
    """One stable issue summarized without document content."""

    model_config = ConfigDict(extra="forbid")

    reason_code: str
    message: str
    domain: str
    affected_line_ids: list[str] = Field(default_factory=list)
    field_keys: list[str] = Field(default_factory=list)


class WorkflowPrimaryAction(BaseModel):
    """One unambiguous primary CTA for the active workflow stage."""

    model_config = ConfigDict(extra="forbid")

    label: str
    allowed: bool
    href: str
    blockers: list[WorkflowIssue] = Field(default_factory=list)


class BatchWorkflowNavigation(BaseModel):
    """Business-stage state derived from existing packet and readiness contracts."""

    model_config = ConfigDict(extra="forbid")

    stage: BatchWorkflowStage
    issue_count: int = Field(ge=0)
    issues: list[WorkflowIssue] = Field(default_factory=list)
    continuable_domains: list[str] = Field(default_factory=list)
    primary_action: WorkflowPrimaryAction


def build_batch_workflow_navigation(
    job: BatchJob,
    *,
    stage: BatchWorkflowStage | None = None,
) -> BatchWorkflowNavigation:
    """Project four business stages from existing workflow contracts.

    This projection does not advance a job, create a snapshot, or alter legal
    readiness. It only makes the current safest next action explicit.
    """

    active_stage = stage or _stage_for_job(job)
    decision_readiness = build_action_readiness(job, BatchWorkflowAction.RUN_CUSTOMS_DECISIONS)
    approval_readiness = build_action_readiness(job, BatchWorkflowAction.APPROVE_FOR_DECLARATION)
    snapshot_readiness = build_action_readiness(
        job,
        BatchWorkflowAction.CREATE_BG415A_SNAPSHOT,
    )
    declaration_blockers = (
        snapshot_readiness.blockers
        if active_stage is BatchWorkflowStage.DECLARATION
        else []
    )
    issues = _issues(
        job,
        decision_readiness.blockers,
        decision_readiness.warnings,
        approval_readiness.blockers,
        declaration_blockers,
    )
    continuable = _continuable_domains(job)
    return BatchWorkflowNavigation(
        stage=active_stage,
        issue_count=len(issues),
        issues=issues,
        continuable_domains=continuable,
        primary_action=_primary_action(
            job,
            stage=active_stage,
            issues=issues,
            approval_allowed=approval_readiness.allowed,
            approval_blockers=approval_readiness.blockers,
            snapshot_allowed=snapshot_readiness.allowed,
            snapshot_blockers=snapshot_readiness.blockers,
        ),
    )


def build_batch_workflow_stepper(
    job: BatchJob,
    *,
    active_stage: BatchWorkflowStage,
) -> BatchWorkflowStepper:
    """Project strict sequential stepper states from existing readiness contracts.

    A step is shown as complete only when its specific prerequisite is safe.
    This deliberately keeps later stages disabled while verification or
    classification/value review remains unresolved; it does not change the
    underlying route or legal-readiness contracts.
    """

    documents_complete = getattr(job, "document_bundle", None) is not None
    verification_ready = documents_complete and _verification_is_resolved(job)
    classification_ready = verification_ready and build_action_readiness(
        job,
        BatchWorkflowAction.APPROVE_FOR_DECLARATION,
    ).allowed

    return BatchWorkflowStepper(
        steps=[
            WorkflowStepperStep(
                stage=BatchWorkflowStage.DOCUMENTS,
                state=(
                    WorkflowStepState.COMPLETED
                    if documents_complete
                    else WorkflowStepState.ACTIVE
                ),
                enabled=True,
            ),
            WorkflowStepperStep(
                stage=BatchWorkflowStage.GOODS,
                state=_step_state(
                    resolved=verification_ready,
                    enabled=documents_complete,
                    active=active_stage is BatchWorkflowStage.GOODS,
                ),
                enabled=documents_complete,
            ),
            WorkflowStepperStep(
                stage=BatchWorkflowStage.CUSTOMS_DECISIONS,
                state=_step_state(
                    resolved=classification_ready,
                    enabled=verification_ready,
                    active=active_stage is BatchWorkflowStage.CUSTOMS_DECISIONS,
                ),
                enabled=verification_ready,
            ),
            WorkflowStepperStep(
                stage=BatchWorkflowStage.DECLARATION,
                state=_step_state(
                    resolved=False,
                    enabled=classification_ready,
                    active=active_stage is BatchWorkflowStage.DECLARATION,
                ),
                enabled=classification_ready,
            ),
        ]
    )


def _step_state(
    *,
    resolved: bool,
    enabled: bool,
    active: bool,
) -> WorkflowStepState:
    """Choose one visual state without marking unresolved work successful."""

    if not enabled:
        return WorkflowStepState.DISABLED
    if resolved:
        return WorkflowStepState.COMPLETED
    if active:
        return WorkflowStepState.ACTIVE
    return WorkflowStepState.ATTENTION


def _verification_is_resolved(job: BatchJob) -> bool:
    """Return whether source verification has no pending human-review work."""

    decision_readiness = build_action_readiness(
        job,
        BatchWorkflowAction.RUN_CUSTOMS_DECISIONS,
    )
    if not decision_readiness.allowed:
        return False

    report = getattr(job, "document_validation_report", None)
    if any(
        str(getattr(issue, "severity", "")) in {"blocking", "review_required"}
        for issue in tuple(getattr(report, "issues", ()) or ())
    ):
        return False

    summary = getattr(job, "packet_review_summary", None)
    summary_status = str(getattr(getattr(summary, "status", None), "value", getattr(summary, "status", "")))
    if summary is not None and summary_status != "ready":
        return False

    queue = getattr(job, "packet_review_queue", None)
    return not any(
        str(getattr(getattr(item, "status", None), "value", getattr(item, "status", "")))
        in {"blocked", "needs_review", "review_required"}
        for item in tuple(getattr(queue, "items", ()) or ())
    )


def _stage_for_job(job: BatchJob) -> BatchWorkflowStage:
    """Return the safest visible business stage for a persisted batch job."""

    status = str(getattr(getattr(job, "status", None), "value", getattr(job, "status", "")))
    handoff = getattr(job, "approved_extraction_handoff", None)
    handoff_status = str(getattr(getattr(handoff, "status", None), "value", getattr(handoff, "status", "")))
    if status == "blocked_before_decision" or handoff_status not in {"", "ready"}:
        return BatchWorkflowStage.GOODS
    if handoff is None and not list(getattr(job, "items", ()) or ()):
        return BatchWorkflowStage.GOODS
    return BatchWorkflowStage.CUSTOMS_DECISIONS


def _issues(
    job: BatchJob,
    decision_blockers: list[ActionBlocker],
    decision_warnings: list[ActionBlocker],
    approval_blockers: list[ActionBlocker],
    declaration_blockers: list[ActionBlocker],
) -> list[WorkflowIssue]:
    """Combine current stable issue codes without double counting them."""

    combined = [
        *decision_blockers,
        *decision_warnings,
        *approval_blockers,
        *declaration_blockers,
    ]
    projection = build_customs_decision_table(job)
    for row in projection.rows:
        for reason_code in [
            *row.blocker_reason_codes,
            *row.taric.reason_codes,
            *row.origin.reason_codes,
            *row.duty.reason_codes,
            *row.customs_value.reason_codes,
        ]:
            combined.append(
                ActionBlocker(
                    reason_code=reason_code,
                    message=_reason_message(reason_code),
                    affected_line_ids=[row.line_id],
                )
            )
    issues: list[WorkflowIssue] = []
    seen: dict[tuple[str, str], int] = {}
    for blocker in combined:
        reason_code = blocker.reason_code.strip()
        if not reason_code:
            continue
        line_ids = sorted(set(blocker.affected_line_ids)) or [""]
        for line_id in line_ids:
            issue_key = (reason_code, line_id)
            existing_index = seen.get(issue_key)
            if existing_index is None:
                seen[issue_key] = len(issues)
                issues.append(
                    WorkflowIssue(
                        reason_code=reason_code,
                        message=blocker.message.strip() or _reason_message(reason_code),
                        domain=_domain_for_reason(reason_code, blocker.field_keys),
                        affected_line_ids=[line_id] if line_id else [],
                        field_keys=sorted(set(blocker.field_keys)),
                    )
                )
                continue
            existing = issues[existing_index]
            existing.field_keys = sorted(set(existing.field_keys) | set(blocker.field_keys))
            if existing.message == _reason_message(reason_code) and blocker.message.strip():
                existing.message = blocker.message.strip()
    return issues


def _continuable_domains(job: BatchJob) -> list[str]:
    """Return domain actions that can safely continue despite other issues."""

    domains = (
        ("classification", BatchWorkflowAction.CONFIRM_CLASSIFICATION),
        ("origin", BatchWorkflowAction.CONFIRM_ORIGIN),
        ("valuation", BatchWorkflowAction.CONFIRM_VALUATION),
    )
    line_ids = [str(item.line_id) for item in job.items if item.line_id]
    allowed: list[str] = []
    for domain, action in domains:
        if any(build_action_readiness(job, action, line_id=line_id).allowed for line_id in line_ids):
            allowed.append(domain)
    return allowed


def _primary_action(
    job: BatchJob,
    *,
    stage: BatchWorkflowStage,
    issues: list[WorkflowIssue],
    approval_allowed: bool,
    approval_blockers: list[ActionBlocker],
    snapshot_allowed: bool,
    snapshot_blockers: list[ActionBlocker],
) -> WorkflowPrimaryAction:
    """Choose exactly one stage-appropriate CTA without relaxing readiness."""

    source_href = f"/batch/packet-review/{job.job_id}/surface"
    if stage is BatchWorkflowStage.GOODS:
        blockers = [item for item in issues if item.domain in {"goods", "documents"}] or issues
        return WorkflowPrimaryAction(
            label=f"Resolve {max(1, len(blockers))} blocking issues",
            allowed=True,
            href=source_href,
            blockers=blockers,
        )
    if stage is BatchWorkflowStage.DECLARATION:
        blockers = _action_issues(snapshot_blockers)
        return WorkflowPrimaryAction(
            label="Create declaration snapshot",
            allowed=snapshot_allowed,
            href=f"/batch/export/{job.job_id}/xml/setup",
            blockers=blockers,
        )
    if approval_allowed:
        return WorkflowPrimaryAction(
            label="Prepare declaration",
            allowed=True,
            href=f"/batch/workflow/{job.job_id}/declaration",
        )
    blockers = _action_issues(approval_blockers)
    return WorkflowPrimaryAction(
        label=f"Review {max(1, len(blockers))} required decisions",
        allowed=False,
        href=source_href,
        blockers=blockers,
    )


def _action_issues(blockers: list[ActionBlocker]) -> list[WorkflowIssue]:
    return [
        WorkflowIssue(
            reason_code=blocker.reason_code,
            message=blocker.message,
            domain=_domain_for_reason(blocker.reason_code, blocker.field_keys),
            affected_line_ids=sorted(set(blocker.affected_line_ids)),
            field_keys=sorted(set(blocker.field_keys)),
        )
        for blocker in blockers
    ]


def _domain_for_reason(reason_code: str, field_keys: list[str]) -> str:
    """Map stable blocker metadata to a business review domain."""

    value = reason_code.casefold()
    keys = " ".join(field_keys).casefold()
    domain_keywords = {
        "classification": ("classification", "taric"),
        "origin": ("origin", "country.origin", "certificate"),
        "valuation": ("valuation", "freight", "insurance", "incoterm", "customs_value"),
        "duty": ("duty", "treatment"),
        "regulatory": ("regulatory", "ntm"),
    }
    for domain, keywords in domain_keywords.items():
        if any(keyword in value or keyword in keys for keyword in keywords):
            return domain
    if value.startswith(
        (
            "document",
            "ocr",
            "pre_decision",
            "approved_handoff",
            "line_set",
            "missing_primary_goods",
            "action.line",
        )
    ):
        return "goods"
    return "declaration"


def _reason_message(reason_code: str) -> str:
    """Return an export-safe fallback when a stable code lacks UI copy."""

    return reason_code.replace("_", " ").replace(".", ": ").capitalize()
