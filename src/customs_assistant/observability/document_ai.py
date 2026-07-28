"""Privacy-safe Document AI observability helpers."""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from customs_assistant.observability.decision import (
    record_metric_count,
    record_metric_tag,
)
from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import (
    TelemetryContext,
    TelemetryEvent,
    TelemetrySeverity,
    TelemetryStatus,
    TelemetryValue,
)
from customs_assistant.observability.redaction import REDACTED, redact_text

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.models import (
        ExtractionRunTrace,
        FieldVerificationBatch,
    )

logger = logging.getLogger(__name__)

MATERIAL_FIELD_VERIFICATION_STARTED = "document_ai.material_field_verification_started"
MATERIAL_FIELD_VERIFICATION_COMPLETED = "document_ai.material_field_verification_completed"
MATERIAL_FIELD_VERIFICATION_REVIEW_REQUIRED = (
    "document_ai.material_field_verification_review_required"
)
PACKET_CONSISTENCY_REVIEW_COMPLETED = (
    "document_ai.packet_consistency_review_completed"
)
PACKET_REVIEW_QUEUE_BUILT = "document_ai.packet_review_queue_built"
PACKET_READINESS_RESOLVED = "document_ai.packet_readiness_resolved"
EFFECTIVE_CONFIRMATIONS_RESOLVED = (
    "document_ai.effective_confirmations_resolved"
)
EXTRACTION_RUN_COMPLETED = "document_ai.extraction_run_completed"
EXTRACTION_SHADOW_COMPLETED = "document_ai.extraction_shadow_completed"

_SAFE_LABEL_PATTERN = re.compile(r"[^a-z0-9_.-]+")
_VERDICT_KEYS = ("confirmed", "disputed", "ambiguous", "missing", "not_checked")


def emit_document_ai_event(
    event_name: str,
    *,
    metadata: Mapping[str, object] | None = None,
    status: TelemetryStatus = TelemetryStatus.SUCCESS,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit one Document AI event without interrupting packet processing.

    Args:
        event_name: Stable event name.
        metadata: Count-only or low-cardinality scalar metadata.
        status: Event status.
        context: Optional correlation context.

    Returns:
        Emitted event, or ``None`` when observability emission failed.
    """

    try:
        return emit_event(
            event_name,
            context=context,
            severity=TelemetrySeverity.INFO,
            status=status,
            metadata=dict(metadata or {}),
        )
    except Exception as exc:  # pragma: no cover - defensive observability boundary
        logger.debug("document_ai.observability_event_failed: %s", exc)
        return None


def emit_extraction_run_completed(
    trace: ExtractionRunTrace | object,
    *,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit one count-only terminal extraction event.

    The persisted run/document IDs are already opaque technical identifiers.
    OCR text, filenames, values, evidence, prompts, responses, reason strings,
    and exception messages are deliberately excluded.
    """

    terminal_status = safe_label(
        _mapping_or_attr(trace, "terminal_status", "not_checked")
    ) or "not_checked"
    first_failing_stage = safe_label(
        _mapping_or_attr(trace, "first_failing_stage", "not_checked")
    ) or "not_checked"
    status = (
        TelemetryStatus.FAILURE
        if terminal_status == "failed"
        else TelemetryStatus.BLOCKED
        if terminal_status == "blocked"
        else TelemetryStatus.HUMAN_REVIEW
        if terminal_status == "needs_review"
        else TelemetryStatus.FALLBACK
        if terminal_status == "not_checked"
        else TelemetryStatus.SUCCESS
    )
    run_id = safe_label(_mapping_or_attr(trace, "run_id", ""))
    document_id = safe_label(_mapping_or_attr(trace, "document_id", ""))
    effective_context = context or TelemetryContext(
        trace_id=run_id or "trace_not_checked",
        document_id=document_id or None,
    )
    return emit_document_ai_event(
        EXTRACTION_RUN_COMPLETED,
        context=effective_context,
        status=status,
        metadata={
            "run_id": run_id,
            "document_id": document_id,
            "document_type": safe_label(
                _mapping_or_attr(trace, "schema_document_type", "unknown")
            )
            or "unknown",
            "terminal_status": terminal_status,
            "first_failing_stage": first_failing_stage,
            "event_count": len(_sequence(_mapping_or_attr(trace, "events", []))),
            "issue_count": len(
                _sequence(_mapping_or_attr(trace, "issue_codes", []))
            ),
            "repair_attempt_count": max(
                _int_value(
                    _mapping_or_attr(trace, "repair_attempt_count", 0)
                )
                or 0,
                0,
            ),
            "truncated": bool(_mapping_or_attr(trace, "truncated", False)),
            "prompt_version": safe_label(
                _mapping_or_attr(trace, "prompt_version", "not_checked")
            )
            or "not_checked",
            "extractor_version": safe_label(
                _mapping_or_attr(trace, "extractor_version", "not_checked")
            )
            or "not_checked",
            "extraction_profile_version": safe_label(
                _mapping_or_attr(trace, "extraction_profile_version", "not_checked")
            )
            or "not_checked",
        },
    )


def emit_extraction_shadow_completed(
    report: object,
    *,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit only redacted profile identities, counts, timing, cost, and reasons."""

    active_counts = _mapping_or_attr(report, "active_counts", {})
    candidate_counts = _mapping_or_attr(report, "candidate_counts", {})
    reason_codes = _sequence(_mapping_or_attr(report, "reason_codes", ()))
    status_label = safe_label(_mapping_or_attr(report, "status", "needs_review"))
    return emit_document_ai_event(
        EXTRACTION_SHADOW_COMPLETED,
        context=context,
        status=(
            TelemetryStatus.SUCCESS
            if status_label == "complete"
            else TelemetryStatus.HUMAN_REVIEW
        ),
        metadata={
            "active_profile_version": safe_label(
                _mapping_or_attr(report, "active_profile_version", "not_checked")
            )
            or "not_checked",
            "candidate_profile_version": safe_label(
                _mapping_or_attr(report, "candidate_profile_version", "not_checked")
            )
            or "not_checked",
            "status": status_label or "needs_review",
            "reason_count": len(reason_codes),
            "cost_status": safe_label(
                _mapping_or_attr(report, "cost_status", "not_checked")
            )
            or "not_checked",
            "latency_limit_ms": _int_value(
                _mapping_or_attr(report, "latency_limit_ms", 0)
            )
            or 0,
            "active_document_count": _int_value(
                _mapping_or_attr(active_counts, "document_count", 0)
            )
            or 0,
            "candidate_document_count": _int_value(
                _mapping_or_attr(candidate_counts, "document_count", 0)
            )
            or 0,
            "active_field_count": _int_value(
                _mapping_or_attr(active_counts, "field_count", 0)
            )
            or 0,
            "candidate_field_count": _int_value(
                _mapping_or_attr(candidate_counts, "field_count", 0)
            )
            or 0,
            "active_row_count": _int_value(
                _mapping_or_attr(active_counts, "row_count", 0)
            )
            or 0,
            "candidate_row_count": _int_value(
                _mapping_or_attr(candidate_counts, "row_count", 0)
            )
            or 0,
            "active_covered_key_count": _int_value(
                _mapping_or_attr(active_counts, "covered_key_count", 0)
            )
            or 0,
            "candidate_covered_key_count": _int_value(
                _mapping_or_attr(candidate_counts, "covered_key_count", 0)
            )
            or 0,
            "active_issue_count": _int_value(
                _mapping_or_attr(active_counts, "issue_count", 0)
            )
            or 0,
            "candidate_issue_count": _int_value(
                _mapping_or_attr(candidate_counts, "issue_count", 0)
            )
            or 0,
            "candidate_latency_ms": _int_value(
                _mapping_or_attr(report, "candidate_latency_ms", 0)
            )
            or 0,
        },
    )


def emit_material_field_verification_started(
    *,
    document_type: object,
    candidate_count: int,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit a count-only material field verifier start event."""

    return emit_document_ai_event(
        MATERIAL_FIELD_VERIFICATION_STARTED,
        context=context,
        status=TelemetryStatus.STARTED,
        metadata={
            "document_type": safe_label(document_type) or "unknown",
            "candidate_count": max(candidate_count, 0),
        },
    )


def emit_material_field_verification_completed(
    *,
    batch: FieldVerificationBatch | object,
    document_type: object,
    candidate_count: int,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit count-only material field verifier completion metadata."""

    metadata = field_verification_metadata(
        batch,
        document_type=document_type,
        candidate_count=candidate_count,
    )
    status = (
        TelemetryStatus.HUMAN_REVIEW
        if _int_metadata(metadata, "review_required_count") > 0
        else TelemetryStatus.SUCCESS
    )
    return emit_document_ai_event(
        MATERIAL_FIELD_VERIFICATION_COMPLETED,
        context=context,
        status=status,
        metadata=metadata,
    )


def emit_material_field_verification_review_required(
    *,
    batch: FieldVerificationBatch | object,
    document_type: object,
    candidate_count: int,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit a count-only event when verifier output needs human review."""

    metadata = field_verification_metadata(
        batch,
        document_type=document_type,
        candidate_count=candidate_count,
    )
    if _int_metadata(metadata, "review_required_count") <= 0:
        return None
    return emit_document_ai_event(
        MATERIAL_FIELD_VERIFICATION_REVIEW_REQUIRED,
        context=context,
        status=TelemetryStatus.HUMAN_REVIEW,
        metadata=metadata,
    )


def field_verification_metadata(
    batch: FieldVerificationBatch | object,
    *,
    document_type: object,
    candidate_count: int,
) -> dict[str, TelemetryValue]:
    """Return scalar verifier counts without raw field values or evidence."""

    results = _sequence(getattr(batch, "results", []))
    verdict_counts = Counter(_safe_verdict(result) for result in results)
    needs_review_count = sum(1 for result in results if _needs_review(result))
    review_issue_count = len(_sequence(getattr(batch, "review_issues", [])))
    metadata: dict[str, TelemetryValue] = {
        "document_type": safe_label(document_type) or "unknown",
        "candidate_count": max(candidate_count, 0),
        "result_count": len(results),
        "review_required_count": max(needs_review_count, review_issue_count),
    }
    for verdict in _VERDICT_KEYS:
        metadata[f"{verdict}_count"] = verdict_counts.get(verdict, 0)
    return metadata


def emit_packet_consistency_review_completed(
    report: object,
    *,
    extra_metadata: Mapping[str, object] | None = None,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit scalar packet consistency review counts."""

    metadata = packet_consistency_metadata(report)
    metadata.update(_safe_extra_metadata(extra_metadata))
    status = (
        TelemetryStatus.BLOCKED
        if metadata.get("packet_status") == "blocked"
        else TelemetryStatus.HUMAN_REVIEW
        if _int_metadata(metadata, "review_issue_count") > 0
        else TelemetryStatus.SUCCESS
    )
    return emit_document_ai_event(
        PACKET_CONSISTENCY_REVIEW_COMPLETED,
        context=context,
        status=status,
        metadata=metadata,
    )


def packet_consistency_metadata(report: object) -> dict[str, TelemetryValue]:
    """Return scalar packet consistency status and issue counts."""

    issues = _sequence(_mapping_or_attr(report, "issues", []))
    severities = [_safe_severity(_mapping_or_attr(issue, "severity", "")) for issue in issues]
    issue_types = [_mapping_or_attr(issue, "issue_type", "") for issue in issues]
    return {
        "packet_status": safe_label(_mapping_or_attr(report, "status", "not_checked"))
        or "not_checked",
        "issue_count": len(issues),
        "blocking_issue_count": sum(1 for severity in severities if severity == "blocking"),
        "review_issue_count": sum(
            1 for severity in severities if severity == "review_required"
        ),
        "info_issue_count": sum(1 for severity in severities if severity == "info"),
        "issue_type_counts": count_summary(issue_types),
    }


def emit_packet_review_queue_built(
    queue: object,
    *,
    extra_metadata: Mapping[str, object] | None = None,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit scalar packet review queue counts."""

    metadata = packet_review_queue_metadata(queue)
    metadata.update(_safe_extra_metadata(extra_metadata))
    status = (
        TelemetryStatus.BLOCKED
        if metadata.get("packet_status") == "blocked"
        else TelemetryStatus.HUMAN_REVIEW
        if _int_metadata(metadata, "review_required_count") > 0
        else TelemetryStatus.SUCCESS
    )
    record_metric_count(
        "document_ai.packet_review.genuine_decisions",
        _int_metadata(metadata, "blocking_count")
        + _int_metadata(metadata, "review_required_count"),
    )
    return emit_document_ai_event(
        PACKET_REVIEW_QUEUE_BUILT,
        context=context,
        status=status,
        metadata=metadata,
    )


def emit_effective_confirmations_resolved(
    requests: Iterable[object],
    *,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit count-only confirmation disposition telemetry.

    Request questions, proposed values, document names, evidence, and source
    excerpts are intentionally excluded from the event and counters.
    """

    request_items = list(requests)
    status_counts = Counter(
        safe_label(_mapping_or_attr(request, "status", "pending")) or "pending"
        for request in request_items
    )
    superseded_count = status_counts.get("superseded", 0)
    pending_count = status_counts.get("pending", 0)
    record_metric_count(
        "document_ai.confirmations.superseded",
        superseded_count,
    )
    record_metric_count(
        "document_ai.confirmations.genuine_decisions",
        pending_count,
    )
    return emit_document_ai_event(
        EFFECTIVE_CONFIRMATIONS_RESOLVED,
        context=context,
        status=(
            TelemetryStatus.HUMAN_REVIEW
            if pending_count
            else TelemetryStatus.SUCCESS
        ),
        metadata={
            "confirmation_count": len(request_items),
            "superseded_count": superseded_count,
            "genuine_decision_count": pending_count,
            "confirmed_count": status_counts.get("confirmed", 0),
            "rejected_count": status_counts.get("rejected", 0),
        },
    )


def record_goods_source_relink(outcome: str) -> str:
    """Count one automatic goods-source relink outcome.

    Args:
        outcome: Low-cardinality ``success`` or ``failure`` outcome.

    Returns:
        Concrete counter name incremented by the observability registry.

    Raises:
        ValueError: If an unsupported outcome is supplied.
    """

    normalized = safe_label(outcome)
    if normalized not in {"success", "failure"}:
        raise ValueError("goods source relink outcome must be success or failure")
    return record_metric_tag(
        "document_ai.goods_source_relink",
        normalized,
    )


def packet_review_queue_metadata(queue: object) -> dict[str, TelemetryValue]:
    """Return scalar review queue size, severity, and source counts."""

    items = _sequence(_mapping_or_attr(queue, "items", []))
    blocking_count = _int_value(_mapping_or_attr(queue, "blocking_count", None))
    review_required_count = _int_value(
        _mapping_or_attr(queue, "review_required_count", None)
    )
    info_count = _int_value(_mapping_or_attr(queue, "info_count", None))
    if blocking_count is None:
        blocking_count = sum(
            1 for item in items if _safe_severity(_mapping_or_attr(item, "severity", "")) == "blocking"
        )
    if review_required_count is None:
        review_required_count = sum(
            1
            for item in items
            if _safe_severity(_mapping_or_attr(item, "severity", "")) == "review_required"
        )
    if info_count is None:
        info_count = sum(
            1 for item in items if _safe_severity(_mapping_or_attr(item, "severity", "")) == "info"
        )
    return {
        "queue_item_count": len(items),
        "blocking_count": blocking_count,
        "review_required_count": review_required_count,
        "info_count": info_count,
        "packet_status": _packet_status_from_counts(blocking_count, review_required_count),
        "source_type_counts": count_summary(
            _mapping_or_attr(item, "source_type", "unknown") for item in items
        ),
    }


def emit_packet_readiness_resolved(
    readiness: object,
    *,
    extra_metadata: Mapping[str, object] | None = None,
    context: TelemetryContext | None = None,
) -> TelemetryEvent | None:
    """Emit scalar packet readiness state counts."""

    metadata = packet_readiness_metadata(readiness)
    metadata.update(_safe_extra_metadata(extra_metadata))
    status_value = str(metadata.get("packet_status") or "")
    status = (
        TelemetryStatus.BLOCKED
        if status_value == "blocked"
        else TelemetryStatus.HUMAN_REVIEW
        if status_value == "needs_review"
        else TelemetryStatus.SUCCESS
    )
    return emit_document_ai_event(
        PACKET_READINESS_RESOLVED,
        context=context,
        status=status,
        metadata=metadata,
    )


def packet_readiness_metadata(readiness: object) -> dict[str, TelemetryValue]:
    """Return scalar packet readiness lifecycle metadata."""

    return {
        "packet_status": safe_label(_mapping_or_attr(readiness, "status", "not_checked"))
        or "not_checked",
        "required_documents_present": bool(
            _mapping_or_attr(readiness, "required_documents_present", False)
        ),
        "reviewer_approved": bool(_mapping_or_attr(readiness, "reviewer_approved", False)),
        "export_completed": bool(_mapping_or_attr(readiness, "export_completed", False)),
        "open_blocking_issue_count": len(
            _sequence(_mapping_or_attr(readiness, "open_blocking_issue_ids", []))
        ),
        "open_review_issue_count": len(
            _sequence(_mapping_or_attr(readiness, "open_review_issue_ids", []))
        ),
        "open_info_issue_count": len(
            _sequence(_mapping_or_attr(readiness, "open_info_issue_ids", []))
        ),
        "unresolved_issue_count": len(
            _sequence(_mapping_or_attr(readiness, "unresolved_issue_ids", []))
        ),
    }


def document_packet_metadata(bundle: object | None) -> dict[str, TelemetryValue]:
    """Return safe packet document and field-verification summary counts."""

    if bundle is None:
        return {
            "document_count": 0,
            "document_type_counts": "",
            "field_verification_disputed_count": 0,
        }
    documents = _sequence(_mapping_or_attr(bundle, "documents", []))
    field_verifications = _sequence(_mapping_or_attr(bundle, "field_verifications", []))
    return {
        "document_count": len(documents),
        "document_type_counts": count_summary(
            _mapping_or_attr(document, "document_type", "unknown")
            for document in documents
        ),
        "field_verification_disputed_count": field_verification_disputed_count(
            field_verifications
        ),
    }


def validation_report_metadata(report: object | None) -> dict[str, TelemetryValue]:
    """Return safe validation issue summary counts for packet events."""

    if report is None:
        return {"packet_consistency_issue_count": 0}
    issues = _sequence(_mapping_or_attr(report, "issues", []))
    return {
        "packet_consistency_issue_count": sum(
            1
            for issue in issues
            if str(_mapping_or_attr(issue, "issue_id", "")).startswith(
                "packet_consistency:"
            )
        )
    }


def field_verification_disputed_count(batches: Iterable[object]) -> int:
    """Return disputed verifier result count across batches."""

    total = 0
    for batch in batches:
        for result in _sequence(_mapping_or_attr(batch, "results", [])):
            if _safe_verdict(result) == "disputed":
                total += 1
    return total


def count_summary(values: Iterable[object]) -> str:
    """Return a deterministic ``key=count`` scalar summary."""

    counts = Counter(label for value in values if (label := safe_label(value)))
    return ",".join(f"{key}={counts[key]}" for key in sorted(counts))


def safe_label(value: object) -> str:
    """Return a low-cardinality label or ``redacted`` for unsafe text."""

    if value is None:
        return ""
    if hasattr(value, "value"):
        value = value.value
    text = str(value).strip()
    if not text:
        return ""
    redacted = redact_text(text)
    if REDACTED in redacted:
        return "redacted"
    normalized = _SAFE_LABEL_PATTERN.sub("_", redacted.casefold()).strip("_")
    return normalized[:80] if normalized else "unknown"


def _safe_extra_metadata(metadata: Mapping[str, object] | None) -> dict[str, TelemetryValue]:
    safe: dict[str, TelemetryValue] = {}
    for key, value in (metadata or {}).items():
        if value is None or isinstance(value, bool | int | float):
            safe[str(key)] = value
        elif isinstance(value, str):
            safe[str(key)] = safe_label(value)
    return safe


def _safe_verdict(result: object) -> str:
    verdict = _mapping_or_attr(result, "verdict", "")
    value = safe_label(verdict)
    return value if value in _VERDICT_KEYS else "not_checked"


def _needs_review(result: object) -> bool:
    value = _mapping_or_attr(result, "needs_human_review", False)
    return bool(value)


def _safe_severity(value: object) -> str:
    severity = safe_label(value)
    if severity in {"blocking", "blocked", "error"}:
        return "blocking"
    if severity in {"info", "informational"}:
        return "info"
    if severity in {"review_required", "human_review", "warning"}:
        return "review_required"
    return severity or "review_required"


def _mapping_or_attr(value: object, key: str, default: object) -> object:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _sequence(value: object) -> list[object]:
    if value is None:
        return []
    if isinstance(value, Iterable) and not isinstance(value, str | bytes | Mapping):
        return [item for item in value if item is not None]
    return []


def _int_value(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, float):
        return max(int(value), 0)
    return None


def _int_metadata(metadata: Mapping[str, object], key: str) -> int:
    value = metadata.get(key, 0)
    return value if isinstance(value, int) else 0


def _packet_status_from_counts(blocking_count: int, review_required_count: int) -> str:
    if blocking_count > 0:
        return "blocked"
    if review_required_count > 0:
        return "needs_review"
    return "ready"
