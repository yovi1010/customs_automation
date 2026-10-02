"""Calculate draft suggestions without creating an approval or export handoff."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from contextvars import ContextVar
from uuid import uuid4
from typing import TYPE_CHECKING

from customs_assistant.batch.models import BatchJob, BatchDecisionPipelineResult, ProvisionalDecisionPreview
from customs_assistant.core.config import get_config
from customs_assistant.core.classification_evidence import PIPELINE_VERSION
from customs_assistant.observability.journey import failure_metadata, traced_job
from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import TelemetryStatus, TelemetrySeverity

if TYPE_CHECKING:
    from customs_assistant.batch.processor import BatchProcessor

_tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
_stage: ContextVar[dict[str, str] | None] = ContextVar("draft_preview_stage", default=None)
logger = logging.getLogger(__name__)


def set_preview_stage(stage: str) -> None:
    """Record a safe stage label for this calculation's failure diagnostics."""
    state = _stage.get()
    if state is not None:
        state["stage"] = stage
    emit_event("batch.decision.stage.started", status=TelemetryStatus.STARTED, safe_details={"stage": stage})


def preview_input_hash(job: BatchJob) -> str:
    """Bind previews to evidence, dated regulatory context, and model settings."""
    ledger = job.packet_snapshot_ledger
    config = get_config()
    payload = {"pipeline_version": PIPELINE_VERSION,
        "extraction": hashlib.sha256(job.document_bundle.model_dump_json().encode()).hexdigest() if job.document_bundle else None,
        "snapshot": ledger.current_snapshot.content_sha256 if ledger and ledger.snapshots else None,
        "regulatory_context": job.regulatory_context.model_dump(mode="json"),
        "effective_date": str(job.regulatory_effective_date), "invoice_date": str(job.invoice_date),
        "target_market": job.target_market, "trade_direction": job.trade_direction, "language": job.language,
        "classification_model": config.batch_classification.model_dump(mode="json"),
        "origin_model": config.origin.model_dump(mode="json"),
        "valuation_model": config.valuation.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def current_preview(job: BatchJob) -> ProvisionalDecisionPreview | None:
    """Return a preview only for the exact current evidence snapshot."""
    ledger = job.packet_snapshot_ledger
    preview = job.provisional_decision_preview
    if ledger and ledger.snapshots and preview and preview.snapshot_sha256 == ledger.current_snapshot.content_sha256 and preview.input_sha256 == preview_input_hash(job):
        return preview
    return None


def preview_view(job: BatchJob) -> BatchJob:
    """Project provisional results for display only; never persist this view."""
    preview = current_preview(job)
    approval = job.packet_snapshot_ledger.active_approval if job.packet_snapshot_ledger else None
    current_approved_outputs = bool(approval and not job.decision_outputs_stale
        and job.decision_output_snapshot_id == approval.snapshot_id
        and job.decision_output_snapshot_sha256 == approval.snapshot_sha256)
    if preview is None or preview.status != "completed" or current_approved_outputs:
        return job
    return job.model_copy(update={"items": preview.items,
        "classification_workbenches": preview.classifications,
        "declaration_classification_workbenches": preview.classifications,
        "declaration_origin_preferences": preview.origins,
        "domain_failures": preview.calculation.domain_failures if preview.calculation else [],
        "declaration_valuation_worksheet": preview.valuation}, deep=True)


def preview_review_digest(job: BatchJob) -> str:
    """Identify the displayed calculations, including audited manual edits."""
    preview = current_preview(job)
    return hashlib.sha256(preview.model_dump_json().encode()).hexdigest() if preview else ""


def retain_preview_edits(stored: BatchJob, edited_view: BatchJob) -> BatchJob:
    """Save edited preview rows without promoting them to approved outputs.

    Call only after the repository's revision and expected-item checks.
    """
    if stored is edited_view:
        return stored
    preview = current_preview(stored)
    if preview is None or preview.status != "completed":
        raise ValueError("Current preview is not available for editing")
    stored.provisional_decision_preview = preview.model_copy(update={
        "items": edited_view.items, "classifications": edited_view.declaration_classification_workbenches,
        "origins": edited_view.declaration_origin_preferences, "valuation": edited_view.declaration_valuation_worksheet,
    }, deep=True)
    if stored.provisional_decision_preview.calculation is not None:
        calculation = stored.provisional_decision_preview.calculation
        calculation.processed_items = edited_view.items
        calculation.classification_workbenches = edited_view.declaration_classification_workbenches
        calculation.origin_preferences = edited_view.declaration_origin_preferences
        calculation.valuation_worksheet = edited_view.declaration_valuation_worksheet
    return stored


def start_provisional_decision(processor: BatchProcessor, job: BatchJob, *, expected_revision: int) -> None:
    """Start one bounded draft calculation after the route's ownership check."""
    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots or job.document_bundle is None:
        raise ValueError("packet_evidence_missing")
    key = (job.job_id, preview_input_hash(job))
    if key in _tasks and not _tasks[key].done():
        return
    existing = current_preview(job)
    if existing and existing.status == "completed":
        return
    job.provisional_decision_preview = ProvisionalDecisionPreview(snapshot_sha256=ledger.current_snapshot.content_sha256, input_sha256=key[1])
    processor.save_reviewed_job(job, expected_revision=expected_revision)
    task = asyncio.create_task(calculate_provisional_decision(processor, job.model_copy(deep=True), expected_revision=expected_revision))
    _tasks[key] = task
    task.add_done_callback(lambda _: _tasks.pop(key, None))


@traced_job("draft_preview")
async def calculate_provisional_decision(processor: BatchProcessor, job: BatchJob, *, expected_revision: int) -> None:
    """Publish preview-only outputs if no reviewer edit superseded this run."""
    preview = current_preview(job)
    if preview is None:
        return
    started = time.monotonic()
    correlation_id = uuid4().hex
    stage_state = {"stage": "preflight"}
    token = _stage.set(stage_state)
    try:
        result = await asyncio.wait_for(processor.decision_pipeline.run(
            job=job, document_bundle=job.document_bundle, language=job.language,
            classifier=processor.declaration_classifier,
            document_code_expansion_provider=processor.document_code_expansion_provider,
            valuation_provider=processor.declaration_valuation_provider,
            origin_rule_provider=processor.declaration_origin_rule_provider,
            taric_risk_provider=processor.declaration_taric_risk_provider,
            provisional=True,
        ), timeout=300)
        preview = preview.model_copy(update={"status": "completed", "items": result.processed_items,
            "classifications": result.classification_workbenches, "origins": result.origin_preferences,
            "valuation": result.valuation_worksheet,
            "calculation": result if isinstance(result, BatchDecisionPipelineResult) else None}, deep=True)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        duration = int((time.monotonic() - started) * 1000)
        preview = preview.model_copy(update={"status": "failed", "failure_code": type(exc).__name__,
            "failure_stage": stage_state["stage"], "correlation_id": correlation_id, "duration_ms": duration})
        logger.warning("draft_preview_failed stage=%s exception_class=%s duration_ms=%s correlation_id=%s",
            stage_state["stage"], type(exc).__name__, duration, correlation_id)
        emit_event("batch.preview.failed", status=TelemetryStatus.FAILURE, severity=TelemetrySeverity.ERROR,
                   duration_ms=duration, safe_details={"stage": stage_state["stage"],
                   "expected_revision": expected_revision, **failure_metadata(exc)})
    finally:
        _stage.reset(token)
    # Never publish the working job: the pipeline mutates it. Persist only this
    # explicitly provisional DTO, retaining all real approvals/export state.
    latest = processor.get_job(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    if latest is None or latest.packet_snapshot_ledger is None:
        emit_event("batch.preview.discarded", safe_details={"reason_code": "job_missing"})
        return
    if preview_input_hash(latest) != preview.input_sha256:
        emit_event("batch.preview.discarded", safe_details={"reason_code": "inputs_changed"})
        return
    updated = latest.model_copy(deep=True)
    updated.provisional_decision_preview = preview
    try:
        processor.save_reviewed_job(updated, expected_revision=expected_revision)
        emit_event("batch.preview.persisted", status=TelemetryStatus.SUCCESS if preview.status == "completed" else TelemetryStatus.FAILURE,
                   safe_details={"expected_revision": expected_revision})
    except RuntimeError:
        # An edit won the compare-and-swap after the above snapshot check.
        emit_event("batch.preview.discarded", safe_details={"reason_code": "revision_changed"})
        return
