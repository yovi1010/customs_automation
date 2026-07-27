"""Acceptance coverage for the four-stage BATCH workflow navigation."""

from __future__ import annotations

import os
from types import SimpleNamespace

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.i18n import t
from app.pages.batch.fasthtml_routes import (
    DeclarationWorkflowStage,
    ProgressiveReviewTable,
    WorkflowHeader,
    WorkflowPrimaryAction,
)
from customs_assistant.batch.action_readiness import ActionBlocker
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)
from customs_assistant.batch.domain_failures import DecisionDomain, DomainFailureOutcome
from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.batch.workflow_navigation import (
    BatchWorkflowNavigation,
    BatchWorkflowStage,
    WorkflowIssue,
    WorkflowStepState,
    _issues,
    build_batch_workflow_navigation,
    build_batch_workflow_stepper,
)
from customs_assistant.batch.workflow_navigation import (
    WorkflowPrimaryAction as WorkflowPrimaryActionModel,
)
from tests.batch_session_scope import bind_job_to_client
from tests.test_customs_decision_table_projection import _ready_job, _resolved_job

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")


def _origin_failure_job() -> BatchJob:
    """Return a packet where origin needs review but classification remains usable."""

    job = _resolved_job()
    assert job.packet_snapshot_ledger is not None
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.domain_failures = [
        DomainFailureOutcome(
            domain=DecisionDomain.ORIGIN,
            code="origin.provider_unavailable",
            retryable=True,
            safe_message="Origin review is unavailable.",
            stage="test.origin",
            source_snapshot_id=snapshot.snapshot_id,
            source_snapshot_sha256=snapshot.content_sha256,
            affected_line_ids=[job.items[0].line_id],
        )
    ]
    return job


def test_workflow_header_has_ordered_business_stages_and_accessible_navigation() -> None:
    """The visible stepper uses the four business stages, not internal phases."""

    html = to_xml(WorkflowHeader("customs_decisions", job_id="nav-1"))

    labels = ("Documents", "Verification", "Classification &amp; Value", "Declaration")
    positions = [html.index(label) for label in labels]
    assert positions == sorted(positions)
    assert 'role="navigation"' in html
    assert 'aria-label="Batch workflow"' in html
    assert 'aria-current="step"' in html
    assert 'href="/batch/workflow/nav-1/declaration"' in html


def test_stepper_keeps_unresolved_verification_visible_and_later_steps_disabled() -> None:
    """A review-required source conflict must not produce a green downstream path."""

    job = _resolved_job()
    job.document_validation_report = DocumentValidationReport(
        status=DocumentValidationStatus.REVIEW_REQUIRED,
        can_process=True,
        review_issue_count=1,
        issues=[
            DocumentValidationIssue(
                issue_id="value_disagreement",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.goods_value",
                message="Approved sources conflict on the goods value.",
            )
        ],
    )

    stepper = build_batch_workflow_stepper(
        job,
        active_stage=BatchWorkflowStage.DECLARATION,
    )
    states = {step.stage: step for step in stepper.steps}
    html = to_xml(WorkflowHeader("declaration", job_id=job.job_id, job=job))

    assert states[BatchWorkflowStage.GOODS].state is WorkflowStepState.ATTENTION
    assert states[BatchWorkflowStage.CUSTOMS_DECISIONS].state is WorkflowStepState.DISABLED
    assert states[BatchWorkflowStage.DECLARATION].state is WorkflowStepState.DISABLED
    assert 'data-workflow-stage="goods" data-workflow-state="attention"' in html
    assert 'data-workflow-stage="customs_decisions" data-workflow-state="disabled"' in html
    assert 'href="/batch/review/customs-decision-table"' not in html
    assert 'href="/batch/workflow/customs-decision-table/declaration"' not in html


def test_stepper_marks_only_resolved_predecessors_complete() -> None:
    """The declaration stage unlocks only after verification and decisions resolve."""

    job = _resolved_job()
    job.declaration_completeness_resolution = SimpleNamespace(
        can_approve=True,
        blockers=(),
    )

    stepper = build_batch_workflow_stepper(
        job,
        active_stage=BatchWorkflowStage.DECLARATION,
    )
    states = {step.stage: step for step in stepper.steps}

    assert states[BatchWorkflowStage.DOCUMENTS].state is WorkflowStepState.COMPLETED
    assert states[BatchWorkflowStage.GOODS].state is WorkflowStepState.COMPLETED
    assert states[BatchWorkflowStage.CUSTOMS_DECISIONS].state is WorkflowStepState.COMPLETED
    assert states[BatchWorkflowStage.DECLARATION].state is WorkflowStepState.ACTIVE
    assert states[BatchWorkflowStage.DECLARATION].enabled is True


def test_clean_packet_skips_goods_and_opens_customs_decisions() -> None:
    """A current approved packet does not force a redundant Goods step."""

    job = _resolved_job()
    navigation = build_batch_workflow_navigation(job)
    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert navigation.stage is BatchWorkflowStage.CUSTOMS_DECISIONS
    assert 'data-workflow-stage="customs_decisions"' in html
    assert f'href="/batch/packet-review/{job.job_id}/surface"' in html


def test_ambiguous_or_zero_goods_packets_stay_in_goods_with_a_resolution_cta() -> None:
    """Pre-decision blockers and empty packets go to the source-backed Goods stage."""

    for job in (
        BatchJob(job_id="ambiguous-goods", status=JobStatus.BLOCKED_BEFORE_DECISION),
        BatchJob(job_id="empty-goods", status=JobStatus.COMPLETE),
    ):
        navigation = build_batch_workflow_navigation(job)

        assert navigation.stage is BatchWorkflowStage.GOODS
        assert navigation.primary_action.allowed is True
        assert navigation.primary_action.label.startswith("Resolve ")
        assert navigation.primary_action.href == f"/batch/packet-review/{job.job_id}/surface"


def test_origin_conflict_keeps_classification_workbench_accessible() -> None:
    """A later origin concern does not add a duplicate pre-table blocker screen."""

    job = _origin_failure_job()
    navigation = build_batch_workflow_navigation(job)
    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert navigation.stage is BatchWorkflowStage.CUSTOMS_DECISIONS
    assert any(issue.domain == "origin" for issue in navigation.issues)
    assert "classification" in navigation.continuable_domains
    assert "classification may continue" not in html
    assert "affects origin" not in html
    assert 'id="workflow-issue-banner"' not in html


def test_valuation_issue_keeps_classification_and_origin_actions_available() -> None:
    """Missing valuation facts do not hide independently reviewable domains."""

    job = _resolved_job()
    valuation = job.declaration_valuation_worksheet.lines[0].valuation_result
    valuation.customs_value = None
    valuation.finality = "requires_input"
    valuation.missing_information = ("valuation.freight_required",)

    navigation = build_batch_workflow_navigation(job)

    assert any(issue.domain == "valuation" for issue in navigation.issues)
    assert {"classification", "origin"}.issubset(navigation.continuable_domains)


def test_missing_aggregate_metadata_keeps_working_table_accessible() -> None:
    """Declaration metadata gaps do not create a pre-table requirement wall."""

    job = _ready_job()
    navigation = build_batch_workflow_navigation(job)
    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert navigation.stage is BatchWorkflowStage.CUSTOMS_DECISIONS
    assert navigation.primary_action.allowed is False
    assert "Aggregate declaration readiness has not been calculated" not in html
    assert "Fields: declaration.approval" not in html
    assert t("batch.workflow_view_details") not in html
    assert 'data-workflow-primary-action=' not in html


def test_declaration_stage_exposes_readiness_and_source_without_raw_ocr_dump() -> None:
    """The declaration screen is a readiness view, not a raw OCR page."""

    job = _resolved_job()
    html = to_xml(DeclarationWorkflowStage(job.job_id, job))

    assert "Declaration" in html
    assert "Create declaration snapshot" in html
    assert f'href="/batch/packet-review/{job.job_id}/surface"' in html
    assert "raw OCR" not in html.casefold()


def test_declaration_snapshot_cta_uses_snapshot_specific_readiness() -> None:
    """Aggregate approval alone cannot enable a BG415A snapshot action."""

    job = _resolved_job()
    job.declaration_completeness_resolution = SimpleNamespace(
        can_approve=True,
        blockers=(),
    )
    navigation = build_batch_workflow_navigation(
        job,
        stage=BatchWorkflowStage.DECLARATION,
    )
    html = to_xml(DeclarationWorkflowStage(job.job_id, job))

    assert navigation.primary_action.allowed is False
    assert navigation.primary_action.blockers[0].reason_code == "bg415a.domain_readiness_not_checked"
    assert "Current declaration and BG415A readiness must be calculated" in html
    assert "disabled" in html


def test_issue_projection_keeps_same_reason_on_each_affected_line() -> None:
    """A shared reason code must not collapse distinct line-level review work."""

    job = BatchJob(job_id="two-line-valuation")
    issues = _issues(
        job,
        [
            ActionBlocker(
                reason_code="valuation.freight_required",
                message="Freight requires review.",
                affected_line_ids=["line-001"],
            ),
            ActionBlocker(
                reason_code="valuation.freight_required",
                message="Freight requires review.",
                affected_line_ids=["line-002"],
            ),
        ],
        [],
        [],
        [],
    )

    valuation_issues = [issue for issue in issues if issue.domain == "valuation"]
    assert len(valuation_issues) == 2
    assert [issue.affected_line_ids for issue in valuation_issues] == [["line-001"], ["line-002"]]


def test_declaration_route_preserves_job_stage_and_rejects_non_owner() -> None:
    """Refreshing or revisiting a stage remains owner scoped and URL-addressable."""

    from app.main import app, batch_processor

    job = BatchJob(job_id="workflow-route", status=JobStatus.COMPLETE)
    batch_processor.clear_jobs()
    owner_client = TestClient(app)
    batch_processor.jobs[job.job_id] = bind_job_to_client(owner_client, job)

    try:
        first = owner_client.get(f"/batch/workflow/{job.job_id}/declaration")
        refreshed = owner_client.get(f"/batch/workflow/{job.job_id}/declaration")
        other_client = TestClient(app)
        denied = other_client.get(f"/batch/workflow/{job.job_id}/declaration")

        assert first.status_code == 200
        assert refreshed.status_code == 200
        assert 'data-workflow-stage="declaration"' in refreshed.text
        assert 'data-workflow-state="disabled"' in refreshed.text
        assert f'href="/batch/review/{job.job_id}"' not in refreshed.text
        assert denied.status_code == 404
    finally:
        batch_processor.clear_jobs()


def test_working_table_does_not_repeat_developer_requirement_widgets() -> None:
    """Classification lands on row work instead of a second requirement screen."""

    job = _resolved_job()
    job.declaration_completeness_resolution = None
    navigation = build_batch_workflow_navigation(job)
    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert navigation.primary_action.allowed is False
    assert "Review 1 required decisions" not in html
    assert "Resolve issues" not in html
    assert 'id="workflow-issue-banner"' not in html
    assert 'data-workflow-primary-action=' not in html
    assert "Fields:" not in html
    assert t("batch.workflow_view_details") not in html


def test_requirement_details_strip_backend_field_and_line_metadata() -> None:
    """The collapsed requirements list keeps only reviewer-facing copy."""

    job = BatchJob(job_id="sanitized-requirements")
    navigation = BatchWorkflowNavigation(
        stage=BatchWorkflowStage.CUSTOMS_DECISIONS,
        issue_count=1,
        issues=[],
        primary_action=WorkflowPrimaryActionModel(
            label="Review required decision",
            allowed=False,
            href=f"/batch/packet-review/{job.job_id}/surface",
            blockers=[
                WorkflowIssue(
                    reason_code="origin.review_required",
                    message=(
                        "Choose the applicable origin treatment. "
                        "Lines: decl-line-001 Fields: origin.action.agreement_selection"
                    ),
                    domain="origin",
                    affected_line_ids=["decl-line-001"],
                    field_keys=["origin.action.agreement_selection"],
                )
            ],
        ),
    )

    html = to_xml(WorkflowPrimaryAction(job, navigation))

    assert "Choose the applicable origin treatment." in html
    assert "Lines:" not in html
    assert "Fields:" not in html
    assert "origin.action.agreement_selection" not in html
    assert "decl-line-001" not in html
    assert "<details" in html
    assert t("batch.workflow_view_details") in html
