"""Value-pick resolution for the agentic batch flow diffs screen.

Bridges packet comparison matrix picks to the append-only packet review
command log: every "use this value" choice becomes an auditable
``CORRECT_FACT`` command, which updates the reviewed snapshot, clears the
resolved conflict, re-runs validation, and flows into normalized lines,
valuation, and the BG415A mapper through the reviewed-snapshot projection.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from app.pages.batch_flow.diffs import DRAFT_DEFERRED_MISSING_FIELD_KEYS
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
from customs_assistant.batch.document_intelligence.review_corrections import (
    ReviewFieldCorrection,
    project_review_corrections_with_outcomes,
)
from customs_assistant.batch.document_intelligence.review_state import (
    _apply_document_inclusion,
    excluded_document_ids_for_snapshot,
    initialize_packet_review_state,
    project_reviewed_packet,
)

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob

COMPARISON_FIELD_KEYS: frozenset[str] = frozenset(spec.field_key for spec in _FIELD_SPECS)
_DIFF_PICK_REASON = "diff_resolution_value_pick"
_FILE_ID_FROM_DOCUMENT_RE = re.compile(r"^file-(?P<file_id>\d+)(?:-pages-.*)?$")


def changed_scan_type_overrides(
    bundle: object | None,
    overlays: Mapping[str, str],
) -> dict[str, str]:
    """Return document_id → type for overlays that differ from stored types.

    Overlays left as ``unknown`` are skipped so unresolved files stay
    review-only until the reviewer picks a type.
    """

    if bundle is None:
        return {}
    stored: dict[str, str] = {}
    for record in getattr(bundle, "documents", ()) or ():
        document_id = str(getattr(record, "document_id", "") or "")
        if not document_id:
            continue
        stored[document_id] = str(
            getattr(getattr(record, "document_type", None), "value", "") or ""
        )
    changed: dict[str, str] = {}
    for document_id, overlay in overlays.items():
        next_type = str(overlay or "").strip()
        if not next_type or next_type == "unknown":
            continue
        if stored.get(document_id) == next_type:
            continue
        if document_id not in stored:
            continue
        changed[document_id] = next_type
    return changed


def source_file_id_for_document(bundle: object | None, document_id: str) -> int | None:
    """Return the uploaded file id for one bundle document."""

    if bundle is None or not document_id:
        return None
    for record in getattr(bundle, "documents", ()) or ():
        if str(getattr(record, "document_id", "") or "") != document_id:
            continue
        source_file_id = getattr(record, "source_file_id", None)
        if isinstance(source_file_id, int):
            return source_file_id
        break
    match = _FILE_ID_FROM_DOCUMENT_RE.fullmatch(document_id)
    if match is None:
        return None
    return int(match.group("file_id"))


def replace_packet_review_snapshot_preserving_reclassify(job: BatchJob) -> None:
    """Rebuild revision-zero snapshot after a Scan type re-extract.

    Keeps ``RECLASSIFY_DOCUMENT`` overlays for audit. Drops stale Diffs value
    picks because field options may have changed with the new bundle.
    """

    bundle = job.document_bundle
    if bundle is None:
        return
    reclassify = []
    log = job.packet_review_command_log
    if log is not None:
        reclassify = [
            command
            for command in log.commands
            if command.command_type is ReviewCommandType.RECLASSIFY_DOCUMENT
        ]
    ledger, command_log = initialize_packet_review_state(
        packet_id=job.job_id,
        owner_id=job.owner_id,
        bundle=bundle,
        validation_report=job.document_validation_report,
        reviewed_ocr_draft=job.reviewed_ocr_draft,
        reviewed_ocr_rows=job.reviewed_ocr_rows,
    )
    job.packet_snapshot_ledger = ledger
    job.packet_review_command_log = command_log
    for command in reclassify:
        log = job.packet_review_command_log
        append_packet_review_command(
            job,
            actor_id=command.actor_id,
            expected_revision=log.revision if log is not None else 0,
            command_type=ReviewCommandType.RECLASSIFY_DOCUMENT,
            target_id=command.target_id,
            reason=command.reason,
            field_key=command.field_key,
            after_value=command.after_value,
            idempotency_key=command.idempotency_key,
        )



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


def flow_visible_diffs_resolved(job: BatchJob) -> bool:
    """Return whether every diffs-screen field action has a reviewer value.

    Mismatches need a picked value. Required missing fields (origin, or
    logistics mass/packages when the packet has no commercial quantity) need a
    typed value. Missing seller/buyer can be typed on the draft. Optional
    missing logistics cards are informational. Unknown document role cards are
    gated separately until the reviewer picks ignore or support.
    """

    matrix = comparison_matrix_for_job(job)
    for field in getattr(matrix, "fields", ()) or ():
        status = str(getattr(getattr(field, "status", None), "value", "") or getattr(field, "status", "") or "")
        selected = str(getattr(field, "selected_value", "") or "").strip()
        required = bool(getattr(field, "required", True))
        field_key = str(getattr(field, "field_key", "") or "")
        if status == "mismatch" and not selected:
            return False
        if status == "missing" and required and not selected:
            if field_key in DRAFT_DEFERRED_MISSING_FIELD_KEYS:
                continue
            if field_key == "country.origin_country" and origin_is_explicitly_unknown(job):
                continue
            return False
    return True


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
    ledger = job.packet_snapshot_ledger
    evidence_bundle = bundle.model_copy(deep=True)
    if ledger is not None and ledger.snapshots:
        bundle = project_reviewed_packet(bundle, ledger.current_snapshot)
        _apply_document_inclusion(evidence_bundle, excluded_document_ids_for_snapshot(ledger.current_snapshot))
    consistency_report = PacketConsistencyReviewer().review(bundle)
    matrix = build_packet_comparison_matrix(
        bundle,
        consistency_report=consistency_report,
        selected_values=matrix_selected_values(job),
    )
    original_fields = {field.field_key: field for field in build_packet_comparison_matrix(
        evidence_bundle, consistency_report=consistency_report).fields}
    for field in matrix.fields:
        original = original_fields.get(field.field_key)
        if original is not None and original.sources:
            # A reviewer correction must never rewrite what a document said.
            field.sources = original.sources
            if field.status == "mismatch" and original.options:
                field.options = original.options
    return matrix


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
        if (command.command_type is ReviewCommandType.EDIT_GOODS_ROW
                and str(command.field_key or "").startswith("goods-line:")
                and command.after_value is not None):
            selected[command.field_key] = command.after_value
        if (
            command.command_type is ReviewCommandType.CORRECT_FACT
            and command.target_id in COMPARISON_FIELD_KEYS
            and command.after_value is not None
        ):
            selected[command.target_id] = command.after_value
    ledger = getattr(job, "packet_snapshot_ledger", None)
    if ledger is not None and len(ledger.current_snapshot.reviewed_rows) == 1:
        row = ledger.current_snapshot.reviewed_rows[0]
        for command in reversed(log.commands):
            if (
                command.command_type is ReviewCommandType.EDIT_GOODS_ROW
                and command.target_id == row.line_id
                and command.goods_row is not None
            ):
                selected["goods.description"] = command.goods_row.description
                break
    if origin_is_explicitly_unknown(job):
        selected.pop("country.origin_country", None)
    return selected


def origin_is_explicitly_unknown(job: BatchJob) -> bool:
    """Return whether the packet-default origin was deliberately left absent."""

    ledger = getattr(job, "packet_snapshot_ledger", None)
    return bool(
        ledger is not None
        and ledger.snapshots
        and ledger.current_snapshot.origin_unknown_decision is not None
    )


def apply_explicit_unknown_origin(
    job: BatchJob,
    *,
    actor_id: str,
) -> bool:
    """Record an origin-only insufficient-evidence decision without a country."""

    ensure_job_packet_review_state(job)
    if origin_is_explicitly_unknown(job):
        return False
    log = job.packet_review_command_log
    expected_revision = log.revision if log is not None else 0
    return append_packet_review_command(
        job,
        actor_id=actor_id,
        expected_revision=expected_revision,
        command_type=ReviewCommandType.MARK_ORIGIN_UNKNOWN,
        target_id="country.origin_country",
        field_key="country.origin_country",
        reason="flow_origin_insufficient_evidence",
        idempotency_key=f"flow_origin_unknown:packet_default:r{expected_revision}",
    )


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

    row_target = ["goods-line", *field_key.removeprefix("goods-line:").rsplit(":", 1)] if field_key.startswith("goods-line:") else []
    row_attributes = {"description", "quantity", "unit", "unit_price", "line_value", "currency", "package_count", "net_mass", "gross_mass"}
    if field_key not in COMPARISON_FIELD_KEYS and not (len(row_target) == 3 and row_target[2] in row_attributes):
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
    snapshot = job.packet_snapshot_ledger.current_snapshot
    if row_target:
        return append_packet_review_command(
            job, actor_id=actor_id, expected_revision=expected_revision,
            command_type=ReviewCommandType.EDIT_GOODS_ROW, target_id=row_target[1],
            field_key=field_key, after_value=value.strip(),
            reason=reason, idempotency_key=f"diff_pick:{field_key}:{pick_digest}:r{expected_revision}",
            **{row_target[2]: value.strip()},
        )
    if field_key == "goods.description":
        if len(snapshot.reviewed_rows) != 1:
            raise ValueError(
                "Goods description picks require a specific source row; use the goods-row editor."
            )
        row = snapshot.reviewed_rows[0]
        return append_packet_review_command(
            job,
            actor_id=actor_id,
            expected_revision=expected_revision,
            command_type=ReviewCommandType.EDIT_GOODS_ROW,
            target_id=row.line_id,
            description=value.strip(),
            reason=reason,
            idempotency_key=f"diff_pick:{field_key}:{row.line_id}:{pick_digest}:r{expected_revision}",
        )
    bundle = job.document_bundle
    if bundle is not None:
        projection = project_review_corrections_with_outcomes(
            bundle,
            [
                ReviewFieldCorrection(
                    field_key=field_key,
                    corrected_value=value.strip(),
                    reviewer_id=actor_id,
                    source_document=bundle.primary_goods_document or "",
                    correction_id=f"diff_pick:{field_key}:{pick_digest}",
                )
            ],
        )
        if projection.rejected_corrections:
            raise ValueError(projection.rejected_corrections[0].reason)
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
