"""Value-pick resolution for the agentic batch flow diffs screen.

Bridges packet comparison matrix picks to the append-only packet review
command log: every "use this value" choice becomes an auditable
``CORRECT_FACT`` command, which updates the reviewed snapshot, clears the
resolved conflict, re-runs validation, and flows into normalized lines,
valuation, and the BG415A mapper through the reviewed-snapshot projection.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.document_intelligence.packet_comparison import (
    _FIELD_SPECS,
    PacketComparisonMatrix,
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewCommandType,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob

COMPARISON_FIELD_KEYS: frozenset[str] = frozenset(spec.field_key for spec in _FIELD_SPECS)
_DIFF_PICK_REASON = "diff_resolution_value_pick"


def ensure_job_packet_review_state(job: BatchJob) -> None:
    """Create revision-zero review state when the agentic flow needs a snapshot.

    Diffs picks and proceed commands append to the packet review log. Flow jobs
    can reach the diffs screen with a bundle but no snapshot; create one instead
    of failing with "Reviewed packet snapshot is not available."
    """

    bundle = job.document_bundle
    if bundle is None:
        return
    ledger = job.packet_snapshot_ledger
    if ledger is not None and ledger.snapshots:
        return
    ledger, command_log = initialize_packet_review_state(
        packet_id=job.job_id,
        owner_id=job.owner_id,
        bundle=bundle,
        validation_report=job.document_validation_report,
        reviewed_ocr_draft=job.reviewed_ocr_draft,
        reviewed_ocr_rows=job.reviewed_ocr_rows,
    )
    job.packet_snapshot_ledger = ledger
    if job.packet_review_command_log is None:
        job.packet_review_command_log = command_log


def comparison_matrix_for_job(job: BatchJob) -> PacketComparisonMatrix:
    """Build the diffs-screen comparison matrix with current reviewer picks.

    Args:
        job: Batch job with a reconciled document bundle.

    Returns:
        Deterministic comparison matrix; empty when no bundle exists.
    """

    bundle = job.document_bundle
    if bundle is None:
        return PacketComparisonMatrix()
    consistency_report = PacketConsistencyReviewer().review(bundle)
    return build_packet_comparison_matrix(
        bundle,
        consistency_report=consistency_report,
        selected_values=matrix_selected_values(job),
    )


def matrix_selected_values(job: BatchJob) -> dict[str, str]:
    """Return the latest reviewer value pick per comparison field.

    Args:
        job: Batch job whose review command log records value picks.

    Returns:
        Mapping of comparison field key to the last picked value.
    """

    log = job.packet_review_command_log
    if log is None:
        return {}
    selected: dict[str, str] = {}
    for command in log.commands:
        if (
            command.command_type is ReviewCommandType.CORRECT_FACT
            and command.target_id in COMPARISON_FIELD_KEYS
            and command.after_value is not None
        ):
            selected[command.target_id] = command.after_value
    return selected


def apply_diff_value_pick(
    job: BatchJob,
    *,
    field_key: str,
    value: str,
    actor_id: str,
    reason: str = _DIFF_PICK_REASON,
) -> bool:
    """Record one diffs-screen value pick as an auditable fact correction.

    Args:
        job: Batch job with an initialized packet snapshot ledger.
        field_key: Comparison field key being resolved.
        value: Reviewer-chosen value text.
        actor_id: Reviewer identity for the audit trail.
        reason: Audit reason recorded with the command.

    Returns:
        True when a new command was appended; False for an identical retry.

    Raises:
        ValueError: When the field key is not a supported comparison field.
    """

    if field_key not in COMPARISON_FIELD_KEYS:
        raise ValueError(f"Unsupported comparison field key: {field_key}")
    if not value.strip():
        raise ValueError("A picked value must not be empty.")
    ensure_job_packet_review_state(job)
    if job.packet_snapshot_ledger is None or not job.packet_snapshot_ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available.")
    if matrix_selected_values(job).get(field_key) == value.strip():
        return False
    log = job.packet_review_command_log
    expected_revision = log.revision if log is not None else 0
    pick_digest = hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:16]
    return append_packet_review_command(
        job,
        actor_id=actor_id,
        expected_revision=expected_revision,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id=field_key,
        field_key=field_key,
        after_value=value.strip(),
        reason=reason,
        idempotency_key=f"diff_pick:{field_key}:{pick_digest}:r{expected_revision}",
    )
