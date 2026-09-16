"""Snapshot-bound approval gate for material packet evidence."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.fact_resolution import reviewed_fact_selections
from customs_assistant.batch.document_intelligence.review_state import (
    project_reviewed_packet_with_outcomes,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationSeverity,
)

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob


class MaterialApprovalStatus(StrEnum):
    """Conservative approval state for one immutable packet revision."""

    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"
    NOT_CHECKED = "not_checked"


class MaterialApprovalBlocker(BaseModel):
    """One source-located reason a packet revision cannot be approved."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    issue_id: str
    severity: Literal["blocking", "review"]
    blocks_stage: Literal[
        "none",
        "evidence_approval",
        "decision",
        "filing_export",
    ] = "none"
    field_key: str = ""
    document_id: str = ""
    page_number: int | None = None
    affected_ids: tuple[str, ...] = ()
    message: str
    suggested_action: str = ""
    override_allowed: bool = False


class MaterialApprovalGate(BaseModel):
    """Canonical approval decision bound to an exact reviewed snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    packet_id: str
    revision: int
    snapshot_id: str
    snapshot_sha256: str
    status: MaterialApprovalStatus
    checks_performed: bool
    blockers: tuple[MaterialApprovalBlocker, ...] = ()

    @property
    def can_approve(self) -> bool:
        """Return whether this exact evidence revision may enter reasoning."""

        return self.checks_performed and not any(
            item.blocks_stage == "evidence_approval" for item in self.blockers
        )


def build_material_approval_gate(job: BatchJob) -> MaterialApprovalGate:
    """Build the authoritative document-approval gate for the current revision."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available.")
    snapshot = ledger.current_snapshot
    if snapshot.owner_id != job.owner_id or snapshot.packet_id != job.job_id:
        raise PermissionError("packet snapshot is not accessible")

    blockers: list[MaterialApprovalBlocker] = []
    resolved_warning_ids = {
        issue.issue_id for issue in snapshot.issues if issue.severity == "warning" and issue.resolved
    }
    confirmed_document_names = {
        str(name).strip().casefold()
        for document in (
            job.document_bundle.documents if job.document_bundle is not None else ()
        )
        if document.reviewer_confirmed
        for name in (
            document.filename,
            document.parent_filename,
            document.document_id,
            document.segment_id,
        )
        if str(name or "").strip()
    }
    confirmed_ocr_issue_ids = {
        item.issue_id
        for item in (job.packet_review_queue.items if job.packet_review_queue else ())
        if item.source_type == "ocr_quality"
        and item.field_keys == ["ocr.routing"]
        and item.affected_documents
        and all(
            document.strip().casefold() in confirmed_document_names
            for document in item.affected_documents
        )
    }
    resolved_queue_issue_ids = {
        item.issue_id
        for item in (job.packet_review_queue.items if job.packet_review_queue else ())
        if item.status in {"accepted", "corrected", "rejected", "ignored", "resolved"}
    } | confirmed_ocr_issue_ids
    bundle = job.document_bundle
    checks_performed = bundle is not None
    report = None
    current_validation_issue_ids: set[str] = set()
    current_validation_severity_by_id: dict[str, DocumentValidationSeverity] = {}
    current_validation_stages: dict[str, str | None] = {}
    if bundle is not None:
        projection = project_reviewed_packet_with_outcomes(bundle, snapshot)
        effective_bundle = projection.effective_bundle
        for rejection in projection.rejected_corrections:
            blockers.append(
                MaterialApprovalBlocker(
                    issue_id=f"reviewed_projection.rejected:{rejection.field_key}",
                    severity="blocking",
                    blocks_stage="evidence_approval",
                    field_key=rejection.field_key,
                    affected_ids=(rejection.field_key,),
                    message=rejection.reason,
                    suggested_action=(
                        "Correct the field using its supported packet or source-row review control."
                    ),
                )
            )
        report = DocumentValidationEngine().validate_for_approval(
            effective_bundle,
            existing_report=job.document_validation_report,
            selected_values=reviewed_fact_selections(job.packet_review_command_log, snapshot),
        )
        current_validation_issue_ids = {issue.issue_id for issue in report.issues}
        current_validation_severity_by_id = {
            issue.issue_id: issue.severity for issue in report.issues
        }
        current_validation_stages = {issue.issue_id: issue.blocks_stage for issue in report.issues}
    for issue in snapshot.issues:
        if issue.resolved:
            continue
        if current_validation_severity_by_id.get(issue.issue_id) is DocumentValidationSeverity.INFO:
            continue
        if (
            issue.issue_id in resolved_queue_issue_ids
            and current_validation_severity_by_id.get(issue.issue_id)
            is not DocumentValidationSeverity.BLOCKING
        ):
            continue
        if (
            issue.issue_id not in current_validation_issue_ids
            and not issue.issue_id.startswith("migration:")
        ):
            continue
        stage = current_validation_stages.get(issue.issue_id) or _issue_blocking_stage(issue.issue_id, issue.severity)
        blockers.append(
            MaterialApprovalBlocker(
                issue_id=issue.issue_id,
                severity=(
                    "blocking" if stage == "evidence_approval" else "review"
                ),
                blocks_stage=stage,
                affected_ids=(issue.issue_id,),
                message="Reviewed snapshot has an unresolved material issue.",
                suggested_action="Open the issue, review its evidence, and record a resolution.",
                override_allowed=issue.severity == "warning",
            )
        )

    if bundle is None:
        blockers.append(
            MaterialApprovalBlocker(
                issue_id="packet_material_validation_not_checked",
                severity="blocking",
                blocks_stage="evidence_approval",
                field_key="document.packet",
                affected_ids=(job.job_id,),
                message="Material packet validation has not been run for this revision.",
                suggested_action="Run extraction and packet validation before approval.",
            )
        )
    else:
        assert report is not None
        reviewed_projection_is_usable = _reviewed_projection_is_usable(snapshot)
        reviewed_rows_are_usable = any(
            row.description.strip()
            and (row.line_value is not None or row.quantity is not None)
            for row in snapshot.reviewed_rows
        )
        for issue in report.issues:
            if issue.severity is DocumentValidationSeverity.INFO:
                continue
            if (
                issue.issue_id in resolved_queue_issue_ids
                and issue.severity is not DocumentValidationSeverity.BLOCKING
                and not issue.issue_id.startswith("fact_resolution:")
            ):
                continue
            if (issue.severity is DocumentValidationSeverity.REVIEW_REQUIRED
                    and issue.issue_id in resolved_warning_ids
                    and not issue.issue_id.startswith("fact_resolution:")):
                continue
            if issue.issue_id == "pre_decision_no_normalized_goods_lines" and reviewed_rows_are_usable:
                continue
            if (reviewed_projection_is_usable or reviewed_rows_are_usable) and issue.issue_id in {
                "invoice_line_extraction_not_checked",
                "invoice_line_extraction_failed",
                "invoice_line_coverage_incomplete",
                "invoice_material_verifier_dispute",
            }:
                continue
            stage = issue.blocks_stage or _issue_blocking_stage(issue.issue_id, issue.severity.value)
            blockers.append(
                MaterialApprovalBlocker(
                    issue_id=issue.issue_id,
                    severity=(
                        "blocking"
                        if stage == "evidence_approval"
                        else "review"
                    ),
                    blocks_stage=stage,
                    field_key=issue.field_key,
                    document_id=issue.document,
                    page_number=issue.page_range[0] if issue.page_range else None,
                    affected_ids=tuple(
                        item
                        for item in (issue.field_key, issue.document)
                        if item
                    ),
                    message=issue.message,
                    suggested_action=issue.suggested_action,
                )
            )

    for row in snapshot.reviewed_rows:
        if row.observation_ids or _row_has_manual_command_provenance(job, row.line_id):
            continue
        blockers.append(
            MaterialApprovalBlocker(
                issue_id=f"reviewed_row_source_anchor_missing:{row.line_id}",
                severity="blocking",
                blocks_stage="evidence_approval",
                field_key="goods.line_items",
                affected_ids=(row.line_id,),
                message="Reviewed invoice row has no immutable source observation anchor.",
                suggested_action="Link the row to an exact source observation before approval.",
            )
        )

    # Derived outputs are expected to become stale after review edits. They are
    # rerun from the approved snapshot, so they are audit metadata rather than
    # reviewer decisions or material-approval blockers.

    deduped = tuple(
        sorted(
            {item.issue_id: item for item in blockers}.values(),
            key=lambda item: (item.severity != "blocking", item.issue_id),
        )
    )
    if not checks_performed:
        status = MaterialApprovalStatus.NOT_CHECKED
    elif any(item.blocks_stage == "evidence_approval" for item in deduped):
        status = MaterialApprovalStatus.BLOCKED
    elif deduped:
        status = MaterialApprovalStatus.NEEDS_REVIEW
    else:
        status = MaterialApprovalStatus.READY
    return MaterialApprovalGate(
        packet_id=job.job_id,
        revision=(job.packet_review_command_log.revision if job.packet_review_command_log else snapshot.command_log_position),
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        status=status,
        checks_performed=checks_performed,
        blockers=deduped,
    )


def _issue_blocking_stage(
    issue_id: str,
    severity: str,
) -> Literal["none", "evidence_approval", "decision", "filing_export"]:
    """Classify an issue by the earliest workflow stage it must stop."""

    evidence_issue_ids = {
        "missing_primary_goods_invoice",
        "multiple_primary_goods_invoices",
        "primary_invoice_missing_goods_value_table",
        "invoice_line_extraction_not_checked",
        "invoice_line_extraction_failed",
        "invoice_line_coverage_incomplete",
        "invoice_material_verifier_dispute",
        "pre_decision_no_normalized_goods_lines",
        "pre_decision_goods_line_missing_quantity_or_value",
    }
    if issue_id in evidence_issue_ids or issue_id.startswith("invalid_primary_type:"):
        return "evidence_approval"
    if issue_id.startswith("bundle_conflict:"):
        return "decision"
    if severity == "blocking":
        return "decision"
    return "none"


def _row_has_manual_command_provenance(job: BatchJob, line_id: str) -> bool:
    """Return whether a source-free row is attributable to a manual command."""

    log = job.packet_review_command_log
    if log is None:
        return False
    deleted = False
    manual = False
    for command in log.commands:
        if command.target_id != line_id:
            continue
        if command.command_type is ReviewCommandType.DELETE_GOODS_ROW:
            deleted = True
            continue
        if command.command_type in {
            ReviewCommandType.ADD_GOODS_ROW,
            ReviewCommandType.EDIT_GOODS_ROW,
            ReviewCommandType.REOPEN_GOODS_ROW,
        }:
            deleted = False
            manual = manual or command.manual_entry
    return manual and not deleted


def _reviewed_projection_is_usable(snapshot: object) -> bool:
    """Return whether a source-bound draft fully owns the reviewed line set."""

    projection = getattr(snapshot, "reviewed_ocr_draft", None)
    reviewed_rows = getattr(snapshot, "reviewed_rows", ())
    base_hashes = getattr(snapshot, "base_artifact_hashes", {})
    if projection is None or not reviewed_rows:
        return False
    if "field_goods_candidates_reviewed" not in projection.confirmed_field_keys:
        return False
    if base_hashes.get(f"ocr_review_draft:{projection.document_id}") != projection.content_sha256:
        return False
    if len(projection.included_source_candidate_ids) != len(reviewed_rows):
        return False
    return all(row.description.strip() and row.observation_ids for row in reviewed_rows)


__all__ = [
    "MaterialApprovalBlocker",
    "MaterialApprovalGate",
    "MaterialApprovalStatus",
    "build_material_approval_gate",
]
