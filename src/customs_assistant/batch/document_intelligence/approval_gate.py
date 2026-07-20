"""Snapshot-bound approval gate for material packet evidence."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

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
        """Return true only after checks explicitly pass without blockers."""

        return self.checks_performed and self.status is MaterialApprovalStatus.READY and not self.blockers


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
    for issue in snapshot.issues:
        if issue.resolved:
            continue
        blockers.append(
            MaterialApprovalBlocker(
                issue_id=issue.issue_id,
                severity="blocking" if issue.severity == "blocking" else "review",
                affected_ids=(issue.issue_id,),
                message="Reviewed snapshot has an unresolved material issue.",
                suggested_action="Open the issue, review its evidence, and record a resolution.",
                override_allowed=issue.severity == "warning",
            )
        )

    bundle = job.document_bundle
    checks_performed = bundle is not None
    if bundle is None:
        blockers.append(
            MaterialApprovalBlocker(
                issue_id="packet_material_validation_not_checked",
                severity="blocking",
                field_key="document.packet",
                affected_ids=(job.job_id,),
                message="Material packet validation has not been run for this revision.",
                suggested_action="Run extraction and packet validation before approval.",
            )
        )
    else:
        report = DocumentValidationEngine().validate_for_approval(bundle)
        reviewed_projection_is_usable = _reviewed_projection_is_usable(snapshot)
        reviewed_rows_are_usable = any(
            row.description.strip()
            and (row.line_value is not None or row.quantity is not None)
            and bool(row.observation_ids)
            for row in snapshot.reviewed_rows
        )
        for issue in report.issues:
            if issue.severity is DocumentValidationSeverity.REVIEW_REQUIRED and issue.issue_id in resolved_warning_ids:
                continue
            if issue.issue_id == "pre_decision_no_normalized_goods_lines" and reviewed_rows_are_usable:
                continue
            if reviewed_projection_is_usable and issue.issue_id in {
                "invoice_line_extraction_not_checked",
                "invoice_line_extraction_failed",
                "invoice_line_coverage_incomplete",
                "invoice_material_verifier_dispute",
            }:
                continue
            blockers.append(
                MaterialApprovalBlocker(
                    issue_id=issue.issue_id,
                    severity=(
                        "blocking"
                        if issue.severity is DocumentValidationSeverity.BLOCKING
                        else "review"
                    ),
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
        if row.observation_ids:
            continue
        blockers.append(
            MaterialApprovalBlocker(
                issue_id=f"reviewed_row_source_anchor_missing:{row.line_id}",
                severity="blocking",
                field_key="goods.line_items",
                affected_ids=(row.line_id,),
                message="Reviewed invoice row has no immutable source observation anchor.",
                suggested_action="Link the row to an exact source observation before approval.",
            )
        )

    readiness = job.domain_readiness
    if readiness is not None and (
        readiness.input_snapshot_id != snapshot.snapshot_id
        or readiness.input_snapshot_sha256 != snapshot.content_sha256
    ):
        blockers.append(
            MaterialApprovalBlocker(
                issue_id="packet_readiness_stale_revision",
                severity="blocking",
                field_key="review.revision",
                affected_ids=(snapshot.snapshot_id,),
                message="Canonical readiness belongs to an earlier packet revision.",
                suggested_action="Rerun readiness checks for the current revision.",
            )
        )

    for artifact in job.derived_snapshot_artifacts:
        if not artifact.stale:
            continue
        blockers.append(
            MaterialApprovalBlocker(
                issue_id=f"derived_artifact_stale:{artifact.kind.value}",
                severity="blocking",
                field_key=f"derived.{artifact.kind.value}",
                affected_ids=(artifact.artifact_id,),
                message=f"Downstream {artifact.kind.value} output is stale for this revision.",
                suggested_action=f"Rerun {artifact.kind.value} before approval.",
            )
        )

    deduped = tuple(
        sorted(
            {item.issue_id: item for item in blockers}.values(),
            key=lambda item: (item.severity != "blocking", item.issue_id),
        )
    )
    if not checks_performed:
        status = MaterialApprovalStatus.NOT_CHECKED
    elif any(item.severity == "blocking" for item in deduped):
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
