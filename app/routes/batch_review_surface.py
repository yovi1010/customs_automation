"""Shared evidence projection and audited command adapter for packet review."""

from __future__ import annotations

import ast
import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from app.components.batch_review_surface import (
    PacketReviewDecision,
    PacketReviewDecisionEvidence,
    PacketReviewDecisionHistory,
    PacketReviewSurface,
    ReviewAllocationCandidate,
    ReviewApprovalBlocker,
    ReviewCandidateRow,
    ReviewChargeAllocation,
    ReviewDocument,
    ReviewFact,
    ReviewInvoiceRelationship,
    ReviewRow,
    SourceLink,
)
from app.i18n import t
from app.review_issue_localization import review_issue_field_label
from customs_assistant.batch.document_intelligence.approval_gate import (
    MaterialApprovalBlocker,
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
from customs_assistant.batch.document_intelligence.entity_graph import (
    InvoiceRelationshipDecision,
    approve_candidate_allocation,
    review_invoice_relationship,
)
from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    canonicalize_invoice_coverage_replay_candidates,
    filter_recomputable_invoice_coverage_gaps,
)
from customs_assistant.batch.document_intelligence.extraction_coverage import (
    canonicalize_invoice_coverage_evaluation_input,
    evaluate_invoice_line_coverage,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    FieldValueOrigin,
    FieldVerificationVerdict,
    GoodsLineCandidate,
    InvoiceCoverageEvaluationInput,
    InvoiceLineExtractionResult,
    PriorCustomsOutputField,
)
from customs_assistant.batch.document_intelligence.prior_customs_outputs import (
    build_customs_output_variances,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    PacketReviewCommand,
    PacketReviewCommandLog,
    ReviewCommandSourceReference,
    ReviewCommandType,
    ReviewedGoodsRow,
    ReviewRevisionConflict,
)
from customs_assistant.batch.document_intelligence.review_corrections import (
    ReviewFieldCorrection,
    project_review_corrections_with_outcomes,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem,
    rebuild_review_queue_after_validation,
)
from customs_assistant.batch.document_intelligence.review_state import (
    is_intentionally_nonprojected_review_value_key,
    project_reviewed_packet,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    build_packet_review_summary,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    OriginUnknownDecision,
    ReviewedDocumentInclusionDecision,
    ReviewedPacketSnapshot,
    SnapshotIssue,
    invalidate_for_snapshot_change,
)
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.batch.line_set_integrity import (
    LineSetChangeEvent,
    LineSetChangeType,
    LineSetStage,
    line_set_snapshot_from_reviewed_rows,
)
from customs_assistant.core.config import get_config
from customs_assistant.core.money import normalize_iso_currency_code
from customs_assistant.core.observations import ExactCustomsNumber

if TYPE_CHECKING:
    from collections.abc import Callable

    from customs_assistant.batch.document_intelligence.review_corrections import (
        HumanCorrectionEvent,
    )
    from customs_assistant.batch.document_intelligence.review_questions import ReviewImpactDomain
    from customs_assistant.batch.models import BatchJob
    from customs_assistant.batch.ocr_quality import OcrBoundingBox, OcrLayoutArtifact


_CANDIDATE_REVIEW_COMMANDS = frozenset(
    {
        ReviewCommandType.PROMOTE_CANDIDATE,
        ReviewCommandType.REJECT_CANDIDATE,
        ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
        ReviewCommandType.EDIT_CANDIDATE_FIELD,
        ReviewCommandType.SPLIT_CANDIDATE,
        ReviewCommandType.JOIN_ROW_FRAGMENTS,
        ReviewCommandType.MARK_NOT_FOUND,
    }
)


def _review_fragment(value: str) -> str:
    """Return a conservative HTML fragment identifier."""

    return re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-") or "item"


_RESOLVED_DECISION_STATUSES = frozenset({"accepted", "corrected", "rejected", "ignored", "resolved"})
_STRUCTURED_EVIDENCE_VALUE_RE = re.compile(
    r"^\s*(?P<field>[A-Za-z][A-Za-z0-9_.\[\]-]*)\s+from\s+"
    r"(?P<document>[\w.-]+\.(?:pdf|png|jpe?g|xlsx?|csv|docx?|txt))"
    r"(?:#pages?=(?P<page>[0-9]+))?\s*(?::|=|\s)\s*(?P<value>.+?)\s*$",
    re.IGNORECASE,
)


def build_packet_review_decisions(job: BatchJob) -> tuple[PacketReviewDecision, ...]:
    """Build one actionable decision per canonical field or document target.

    The projection is deliberately derived from persisted review state on every
    render. Browser input therefore cannot broaden the issue IDs or evidence
    affected by a reviewer decision.
    """

    queue = _effective_review_queue(job)
    document_ids = _packet_review_document_ids(job)
    open_items = [
        item
        for item in (queue.items if queue is not None else ())
        if item.status not in _RESOLVED_DECISION_STATUSES
        and not _ocr_review_satisfied_by_document_confirmation(item, job)
    ]
    grouped: dict[tuple[str, str, str], list[ReviewQueueItem]] = {}
    for item in open_items:
        grouped.setdefault(_packet_review_decision_key(item), []).append(item)

    decisions = [
        _packet_review_decision_from_items(items, job=job, document_ids=document_ids)
        for _, items in sorted(grouped.items(), key=lambda entry: entry[0])
    ]
    queued_issue_ids = {issue_id for decision in decisions for issue_id in decision.issue_ids}
    ledger = job.packet_snapshot_ledger
    gate_blockers = build_material_approval_gate(job).blockers if ledger is not None and ledger.snapshots else ()
    for blocker in gate_blockers:
        if blocker.blocks_stage == "none":
            continue
        if blocker.issue_id in queued_issue_ids:
            continue
        decisions.append(
            _packet_review_decision_from_blocker(
                blocker,
                job=job,
                document_ids=document_ids,
            )
        )
    return tuple(
        sorted(
            decisions,
            key=lambda item: (
                0 if item.severity == "blocking" else 1,
                item.field_label.casefold(),
                item.decision_id,
            ),
        )
    )


def _ocr_review_satisfied_by_document_confirmation(
    item: ReviewQueueItem,
    job: BatchJob,
) -> bool:
    """Return whether a document approval already satisfies one OCR-routing item."""

    if (
        item.source_type != "ocr_quality"
        or item.field_keys != ["ocr.routing"]
        or not item.affected_documents
        or job.document_bundle is None
    ):
        return False
    confirmed_document_names = {
        str(name).strip().casefold()
        for document in job.document_bundle.documents
        if document.reviewer_confirmed
        for name in (
            document.filename,
            document.parent_filename,
            document.document_id,
            document.segment_id,
        )
        if str(name or "").strip()
    }
    return all(document.strip().casefold() in confirmed_document_names for document in item.affected_documents)


def build_packet_review_decision_history(
    job: BatchJob,
) -> tuple[PacketReviewDecisionHistory, ...]:
    """Return compact history from append-only corrections and retained queue state."""

    history = _packet_review_decision_history_from_events(job)
    resolved_issue_ids = {event.issue_id for event in job.human_correction_events if event.issue_id}
    queue = _effective_review_queue(job)
    if queue is None:
        return history
    grouped: dict[tuple[str, str, str], list[ReviewQueueItem]] = {}
    for item in queue.items:
        if item.status not in _RESOLVED_DECISION_STATUSES:
            continue
        if item.issue_id in resolved_issue_ids:
            continue
        grouped.setdefault(_packet_review_decision_key(item), []).append(item)
    queue_history: list[PacketReviewDecisionHistory] = []
    for _, items in sorted(grouped.items(), key=lambda entry: entry[0]):
        decision = _packet_review_decision_from_items(
            items,
            job=job,
            document_ids=_packet_review_document_ids(job),
        )
        source_label = (
            f"{decision.evidence[0].document_label} · "
            f"{t('batch.review_issue_pages_label')} {decision.evidence[0].source.page_number or 1}"
            if decision.evidence
            else ""
        )
        queue_history.append(
            PacketReviewDecisionHistory(
                decision_id=decision.decision_id,
                field_label=decision.field_label,
                action_label=_packet_review_decision_status_label(items[0].status),
                source_label=source_label,
            )
        )
    return tuple(
        sorted(
            (*history, *queue_history),
            key=lambda item: (item.resolved_at, item.decision_id),
            reverse=True,
        )
    )


def _packet_review_decision_history_from_events(
    job: BatchJob,
) -> tuple[PacketReviewDecisionHistory, ...]:
    """Project persisted correction events even when revalidation removed an issue."""

    grouped: dict[str, list[HumanCorrectionEvent]] = {}
    for event in job.human_correction_events:
        if not event.issue_id:
            continue
        grouped.setdefault(_packet_review_correction_event_group_key(event.correction_id), []).append(event)
    history: list[PacketReviewDecisionHistory] = []
    for group_key, events in sorted(grouped.items()):
        first = min(events, key=lambda item: item.created_at)
        latest = max(events, key=lambda item: item.created_at)
        source_label = _packet_review_correction_source_label(first)
        history.append(
            PacketReviewDecisionHistory(
                decision_id=_packet_review_correction_history_id(group_key, first.correction_id),
                field_label=_packet_review_decision_field_label_from_key(first.field_key),
                action_label=_packet_review_correction_action_label(first.correction_type),
                source_label=source_label,
                resolved_at=latest.created_at.isoformat(timespec="seconds"),
            )
        )
    return tuple(history)


def _packet_review_correction_event_group_key(correction_id: str) -> str:
    """Return one history group for all issue events from a decision action."""

    if correction_id.startswith("packet-decision:"):
        prefix, separator, event_index = correction_id.rpartition(":")
        if separator and event_index.isdecimal():
            return prefix
    return f"event:{correction_id}"


def _packet_review_correction_history_id(group_key: str, correction_id: str) -> str:
    """Reuse the server-derived decision ID when an event came from this flow."""

    parts = group_key.split(":")
    if len(parts) >= 2 and parts[0] == "packet-decision" and parts[1].startswith("decision-"):
        return parts[1]
    return f"history-{hashlib.sha256(correction_id.encode()).hexdigest()[:16]}"


def _packet_review_correction_action_label(correction_type: str) -> str:
    """Return the localized audit action for a stored correction event."""

    return _packet_review_decision_status_label(
        {
            "accept": "accepted",
            "edit": "corrected",
            "reject": "rejected",
            "ignore_issue": "ignored",
            "resolve_issue": "resolved",
        }.get(correction_type, correction_type)
    )


def _packet_review_correction_source_label(event: HumanCorrectionEvent) -> str:
    """Return non-sensitive selected-source provenance from an audit event."""

    filename = event.filename.strip()
    page_number = event.source_page_number
    if not filename:
        return t("batch.packet_queue_manual_source")
    if page_number:
        return f"{filename} · {t('batch.review_issue_pages_label')} {page_number}"
    return filename


def _effective_review_queue(job: BatchJob) -> ReviewQueue | None:
    """Return persisted queue state without mutating decisions during a read."""

    if job.packet_review_queue is not None:
        return job.packet_review_queue
    if job.document_validation_report is None:
        return None
    return rebuild_review_queue_after_validation(
        job.document_validation_report,
        None,
    )


def _packet_review_decision_key(item: ReviewQueueItem) -> tuple[str, str, str]:
    """Return a stable semantic target so source duplicates share one decision."""

    field_key = next((value for value in item.field_keys if value.strip()), "")
    line_id = next((reference.line_id for reference in item.source_references if reference.line_id), "")
    if field_key:
        return ("field", field_key.strip().casefold(), line_id.strip().casefold())
    document = next(
        (
            value
            for value in (
                *(item.affected_documents or ()),
                *(reference.document for reference in item.source_references),
            )
            if value.strip()
        ),
        "packet",
    )
    return ("document", document.strip().casefold(), item.source_type)


def _packet_review_decision_from_items(
    items: list[ReviewQueueItem],
    *,
    job: BatchJob,
    document_ids: dict[str, str],
) -> PacketReviewDecision:
    """Project grouped queue items into one reviewer-facing decision."""

    first = items[0]
    field_key = next((value for value in first.field_keys if value.strip()), "")
    field_label = _packet_review_decision_field_label(first, field_key=field_key)
    evidence = _packet_review_decision_evidence(items, document_ids=document_ids, field_key=field_key)
    document_target = field_key.startswith("document.")
    kind = (
        "choose_document"
        if document_target
        else "choose_value"
        if field_key and evidence
        else "enter_value"
        if field_key
        else "choose_document"
    )
    decision_id = _packet_review_decision_id(
        kind=kind,
        field_key=field_key,
        issue_ids=tuple(item.issue_id for item in items),
    )
    focus_href = (
        evidence[0].source.href
        if evidence
        else _packet_review_decision_focus_href(
            first,
            document_ids=document_ids,
        )
    )
    correction_href = _packet_review_document_correction_href(first, job=job)
    title_key = {
        "choose_value": "batch.packet_decision_choose_value_title",
        "enter_value": "batch.packet_decision_correct_value_title",
        "choose_document": "batch.packet_decision_choose_document_title",
    }[kind]
    instruction_key = {
        "choose_value": "batch.packet_decision_choose_value_instruction",
        "enter_value": "batch.packet_decision_correct_value_instruction",
        "choose_document": "batch.packet_decision_choose_document_instruction",
    }[kind]
    return PacketReviewDecision(
        decision_id=decision_id,
        issue_ids=tuple(sorted(item.issue_id for item in items)),
        severity=("blocking" if any(item.severity == "blocking" for item in items) else "review"),
        kind=kind,
        target_id=field_key,
        field_key=field_key,
        field_label=field_label,
        title=t(title_key).format(field=field_label),
        instruction=t(instruction_key),
        evidence=evidence,
        focus_href=focus_href,
        correction_href=correction_href,
        supports_manual_correction=bool(field_key) and not document_target,
    )


def _packet_review_decision_from_blocker(
    blocker: MaterialApprovalBlocker,
    *,
    job: BatchJob,
    document_ids: dict[str, str],
) -> PacketReviewDecision:
    """Project a gate-only blocker without falling back to a generic label."""

    field_key = blocker.field_key.strip()
    document = blocker.document_id.strip()
    line_id = next(
        (item for item in blocker.affected_ids if item and item not in {field_key, document}),
        "",
    )
    if blocker.issue_id.startswith("reviewed_row_source_anchor_missing:") and line_id:
        evidence, row_label = _packet_review_provenance_evidence(
            job,
            line_id=line_id,
            document_ids=document_ids,
        )
        return PacketReviewDecision(
            decision_id=_packet_review_decision_id(
                kind="repair_provenance",
                field_key=line_id,
                issue_ids=(blocker.issue_id,),
            ),
            issue_ids=(blocker.issue_id,),
            severity="blocking",
            kind="repair_provenance",
            target_id=line_id,
            field_key="goods.line_items",
            field_label=row_label or line_id,
            title=t("batch.packet_decision_repair_source_title").format(field=row_label or line_id),
            instruction=t("batch.packet_decision_repair_source_instruction"),
            evidence=evidence,
            focus_href=evidence[0].source.href if evidence else f"#line-{_review_fragment(line_id)}",
            supports_manual_correction=False,
        )
    field_label = (
        _packet_review_decision_field_label_from_key(field_key)
        if field_key
        else document or t("batch.packet_decision_packet_evidence")
    )
    document_target = field_key.startswith("document.")
    kind = "choose_document" if document_target or not field_key else "enter_value"
    document_id = document_ids.get(document, document)
    source = SourceLink(
        document_id=document_id or "packet",
        document_label=document,
        page_number=blocker.page_number or 1,
        field_key=field_key,
    )
    evidence = (
        (
            PacketReviewDecisionEvidence(
                option_id="source",
                document_label=document or field_label,
                value="",
                source=source,
            ),
        )
        if document
        else ()
    )
    return PacketReviewDecision(
        decision_id=_packet_review_decision_id(
            kind=kind,
            field_key=field_key,
            issue_ids=(blocker.issue_id,),
        ),
        issue_ids=(blocker.issue_id,),
        severity=blocker.severity,
        kind=kind,
        target_id=field_key or document,
        field_key=field_key,
        field_label=field_label,
        title=t(
            "batch.packet_decision_correct_value_title" if field_key else "batch.packet_decision_choose_document_title"
        ).format(field=field_label),
        instruction=t(
            "batch.packet_decision_correct_value_instruction"
            if field_key
            else "batch.packet_decision_choose_document_instruction"
        ),
        evidence=evidence,
        focus_href=source.href if document else "#packet-facts-table",
        correction_href=_packet_review_document_correction_href_for_document(
            document,
            job=job,
        )
        if kind == "choose_document"
        else "",
        supports_manual_correction=bool(field_key) and not document_target,
    )


def _packet_review_provenance_evidence(
    job: BatchJob,
    *,
    line_id: str,
    document_ids: dict[str, str],
) -> tuple[tuple[PacketReviewDecisionEvidence, ...], str]:
    """Return exact candidate sources matching a reviewed row without positional joins."""

    ledger = job.packet_snapshot_ledger
    bundle = job.document_bundle
    if ledger is None or not ledger.snapshots or bundle is None:
        return (), ""
    row = next(
        (item for item in ledger.current_snapshot.reviewed_rows if item.line_id == line_id),
        None,
    )
    if row is None:
        return (), ""
    candidates = tuple(
        bundle.merged_goods_candidates or bundle.invoice_line_extraction.candidates or bundle.goods_candidates
    )
    direct_matches = [
        candidate for candidate in candidates if candidate.candidate_id and candidate.candidate_id == line_id
    ]
    if len(direct_matches) == 1:
        matching_candidates = direct_matches
    elif direct_matches:
        return (), row.description
    else:
        row_signature = _reviewed_row_source_signature(row)
        matching_candidates = [
            candidate for candidate in candidates if _goods_candidate_source_signature(candidate) == row_signature
        ]
        if len(matching_candidates) != 1:
            return (), row.description
    options: list[PacketReviewDecisionEvidence] = []
    for candidate in sorted(matching_candidates, key=lambda item: item.candidate_id):
        for index, provenance in enumerate(candidate.provenance, start=1):
            observation_ids = tuple(dict.fromkeys(provenance.observation_ids or candidate.observation_ids))
            if (
                not observation_ids
                or provenance.page_number is None
                or not any(
                    (
                        provenance.row_number is not None,
                        provenance.line_number is not None,
                    )
                )
            ):
                continue
            document_label = provenance.source_document or provenance.source_document_id
            document_id = provenance.source_document_id or document_ids.get(
                document_label,
                document_label,
            )
            source = SourceLink(
                document_id=document_id,
                document_label=document_label,
                page_number=provenance.page_number,
                field_key=provenance.field_path or "goods.line_items",
                excerpt=candidate.description[:200],
                table_id=provenance.table_id,
                row_number=provenance.row_number,
                line_number=provenance.line_number,
                observation_ids=observation_ids,
            )
            options.append(
                PacketReviewDecisionEvidence(
                    option_id=_packet_review_decision_option_id(
                        issue_id=f"{line_id}:{candidate.candidate_id}",
                        index=index,
                        value="|".join(observation_ids),
                    ),
                    document_label=document_label,
                    value=candidate.description,
                    source=source,
                    source_candidate_id=candidate.candidate_id,
                )
            )
    return tuple(options), row.description


def _reviewed_row_source_signature(
    row: ReviewedGoodsRow,
) -> tuple[str, str, str, str]:
    """Build the conservative full signature used for legacy source relinking."""

    return (
        normalize_conflict_value("goods.description", row.description).key,
        _exact_customs_number_signature(row.quantity),
        _exact_customs_number_signature(row.line_value),
        (row.currency or "").strip().upper(),
    )


def _goods_candidate_source_signature(
    candidate: GoodsLineCandidate,
) -> tuple[str, str, str, str]:
    """Build a candidate signature comparable with a reviewed goods row."""

    return (
        normalize_conflict_value("goods.description", candidate.description).key,
        _exact_customs_number_signature(candidate.exact_quantity),
        _exact_customs_number_signature(candidate.exact_value),
        candidate.currency.strip().upper(),
    )


def _exact_customs_number_signature(number: ExactCustomsNumber | None) -> str:
    """Return a stable decimal signature without binary-float comparison."""

    if number is None or number.value is None:
        return ""
    return format(number.value.normalize(), "f")


def _packet_review_decision_evidence(
    items: list[ReviewQueueItem],
    *,
    document_ids: dict[str, str],
    field_key: str,
) -> tuple[PacketReviewDecisionEvidence, ...]:
    """Return deterministic, source-backed choices without raw OCR payloads."""

    evidence: list[PacketReviewDecisionEvidence] = []
    seen: set[tuple[str, str, int]] = set()
    for item in items:
        typed_options = _packet_review_typed_evidence_options(
            item,
            document_ids=document_ids,
            field_key=field_key,
        )
        for option in typed_options:
            identity = (
                option.document_label.casefold(),
                option.value.casefold(),
                option.source.page_number or 1,
            )
            if identity in seen:
                continue
            seen.add(identity)
            evidence.append(option)
        if typed_options:
            continue
        pairs = _packet_review_source_value_pairs(item, field_key=field_key)
        for index, (document, value, page_number) in enumerate(pairs, start=1):
            identity = (document.casefold(), value.casefold(), page_number)
            if not value or identity in seen:
                continue
            seen.add(identity)
            document_id = document_ids.get(document, document)
            source = SourceLink(
                document_id=document_id or "packet",
                document_label=document,
                page_number=page_number or 1,
                field_key=field_key,
                excerpt=value[:200],
            )
            evidence.append(
                PacketReviewDecisionEvidence(
                    option_id=_packet_review_decision_option_id(
                        issue_id=item.issue_id,
                        index=index,
                        value=value,
                    ),
                    document_label=document or t("batch.packet_decision_packet_evidence"),
                    value=value,
                    source=source,
                )
            )
    return tuple(
        sorted(
            evidence,
            key=lambda item: (item.document_label.casefold(), item.value.casefold(), item.option_id),
        )
    )


def _packet_review_typed_evidence_options(
    item: ReviewQueueItem,
    *,
    document_ids: dict[str, str],
    field_key: str,
) -> tuple[PacketReviewDecisionEvidence, ...]:
    """Project stable source-bound options without interpreting issue prose."""

    projected: list[PacketReviewDecisionEvidence] = []
    for option in item.evidence_options:
        reference = option.source_reference
        value = option.value
        if (
            not field_key
            or reference.field_key.strip() != field_key
            or not reference.document.strip()
            or not reference.page_range
            or value is None
            or isinstance(value, (dict, list))
        ):
            continue
        rendered_value = str(value).strip()
        if not rendered_value or len(rendered_value) > 200:
            continue
        document = reference.document.strip()
        source = SourceLink(
            document_id=document_ids.get(document, document),
            document_label=document,
            page_number=reference.page_range[0],
            field_key=field_key,
            excerpt=option.safe_excerpt.strip()[:200],
            observation_ids=tuple(reference.observation_ids),
        )
        projected.append(
            PacketReviewDecisionEvidence(
                option_id=option.option_id,
                document_label=document,
                value=rendered_value,
                source=source,
            )
        )
    return tuple(projected)


def _packet_review_source_value_pairs(
    item: ReviewQueueItem,
    *,
    field_key: str,
) -> list[tuple[str, str, int]]:
    """Return only one-to-one, source-bound values eligible for selection."""

    if not field_key:
        return []
    references = [
        reference
        for reference in item.source_references
        if reference.document and reference.field_key.strip() == field_key
    ]
    values = [value.strip() for value in item.evidence_snippets if value.strip()]
    if not references or len(references) != len(values):
        return []
    pairs: list[tuple[str, str, int]] = []
    for reference, value in zip(references, values, strict=True):
        parsed = _packet_review_structured_evidence_value(
            value,
            expected_field_key=field_key,
            expected_document=reference.document,
        )
        if parsed is None:
            continue
        document, parsed_value, parsed_page = parsed
        pairs.append(
            (
                document,
                parsed_value,
                parsed_page or (reference.page_range[0] if reference.page_range else 1),
            )
        )
    return pairs


def _packet_review_structured_evidence_value(
    value: str,
    *,
    expected_field_key: str,
    expected_document: str,
) -> tuple[str, str, int | None] | None:
    """Separate a known backend evidence reference from its extracted value."""

    match = _STRUCTURED_EVIDENCE_VALUE_RE.fullmatch(value)
    if match is None:
        return None
    evidence_field = match.group("field")
    document = match.group("document")
    if (
        _packet_review_field_leaf(evidence_field) != _packet_review_field_leaf(expected_field_key)
        or document.casefold() != expected_document.casefold()
    ):
        return None
    extracted_value = match.group("value").strip()
    if not extracted_value or len(extracted_value) > 200:
        return None
    page_text = match.group("page")
    return document, extracted_value, int(page_text) if page_text else None


def _packet_review_field_leaf(field_key: str) -> str:
    """Return a comparable terminal name for canonical and evidence field paths."""

    normalized = field_key.strip().casefold()
    if not normalized:
        return ""
    return re.split(r"[.\]]", normalized)[-1] or normalized.rsplit(".", 1)[-1]


def _packet_review_decision_field_label(item: ReviewQueueItem, *, field_key: str) -> str:
    """Return a concrete target label for a reviewer decision."""

    if field_key:
        return _packet_review_decision_field_label_from_key(field_key)
    document = next(
        (value for value in (*item.affected_documents, *(ref.document for ref in item.source_references)) if value),
        "",
    )
    return document or t("batch.packet_decision_packet_evidence")


def _packet_review_decision_field_label_from_key(field_key: str) -> str:
    """Never expose the generic affected-field fallback as a decision target."""

    label = review_issue_field_label(field_key)
    generic = t("batch.review_issue_field_fallback")
    if label != generic:
        return label
    return field_key.rsplit(".", 1)[-1].replace("_", " ").strip().capitalize() or t(
        "batch.packet_decision_packet_evidence"
    )


def _packet_review_decision_focus_href(
    item: ReviewQueueItem,
    *,
    document_ids: dict[str, str],
) -> str:
    """Return the closest viewer anchor for a decision without evidence choices."""

    reference = next(
        (reference for reference in item.source_references if reference.document),
        None,
    )
    document = reference.document if reference is not None else next(iter(item.affected_documents), "")
    if document:
        document_id = document_ids.get(document, document)
        return SourceLink(
            document_id=document_id,
            document_label=document,
            page_number=(reference.page_range[0] if reference and reference.page_range else 1),
            field_key=next(iter(item.field_keys), ""),
        ).href
    return "#packet-facts-table"


def _packet_review_document_correction_href(
    item: ReviewQueueItem,
    *,
    job: BatchJob,
) -> str:
    """Return the existing document-review control for a role decision.

    Field decisions stay in this workspace; document-role decisions return to
    the established OCR document review route, where the role can actually be
    changed. A source anchor remains the safe fallback when an uploaded file
    ID is unavailable.
    """

    if item.field_keys and not any(field_key.startswith("document.") for field_key in item.field_keys):
        return ""
    document = next(
        (
            value
            for value in (
                *(item.affected_documents or ()),
                *(reference.document for reference in item.source_references),
            )
            if value
        ),
        "",
    )
    return _packet_review_document_correction_href_for_document(document, job=job)


def _packet_review_document_correction_href_for_document(
    document: str,
    *,
    job: BatchJob,
) -> str:
    """Return the upload or role-review control for one document target."""

    if not document or job.document_bundle is None:
        return "/batch"
    normalized_document = document.casefold()
    source_file_id = next(
        (
            candidate.source_file_id
            for candidate in job.document_bundle.documents
            if candidate.source_file_id is not None
            and normalized_document
            in {
                candidate.filename.casefold(),
                candidate.parent_filename.casefold(),
                candidate.document_id.casefold(),
                candidate.segment_id.casefold(),
            }
        ),
        None,
    )
    return f"/batch/ocr/review/{source_file_id}?sources=true&scope=document" if source_file_id is not None else "/batch"


def _packet_review_document_ids(job: BatchJob) -> dict[str, str]:
    """Return filename-to-source-viewer IDs for the current packet."""

    return {
        document.filename: document.document_id or document.segment_id or document.filename
        for document in (job.document_bundle.documents if job.document_bundle else ())
    }


def _packet_review_decision_id(
    *,
    kind: str,
    field_key: str,
    issue_ids: tuple[str, ...],
) -> str:
    """Return a stable opaque ID derived only from persisted decision state."""

    payload = "|".join((kind, field_key, *sorted(issue_ids)))
    return f"decision-{hashlib.sha256(payload.encode()).hexdigest()[:16]}"


def _packet_review_decision_option_id(*, issue_id: str, index: int, value: str) -> str:
    """Return a stable opaque option ID for server-side selection validation."""

    payload = f"{issue_id}|{index}|{value}"
    return f"option-{hashlib.sha256(payload.encode()).hexdigest()[:16]}"


def _packet_review_decision_status_label(status: str) -> str:
    """Return a compact locale-safe action label for resolved history."""

    return {
        "accepted": t("batch.packet_fact_state_confirmed"),
        "corrected": t("batch.packet_queue_value_updated"),
        "rejected": t("batch.packet_workspace_review_attention"),
        "ignored": t("batch.packet_workspace_review_attention"),
        "resolved": t("batch.packet_workspace_complete"),
    }.get(status, status.replace("_", " ").capitalize())


def build_packet_review_surface(
    job: BatchJob,
    *,
    artifact_loader: Callable[[str], OcrLayoutArtifact] | None = None,
) -> PacketReviewSurface:
    """Build a read-only evidence projection without changing packet state."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available.")
    snapshot = ledger.current_snapshot
    if snapshot.owner_id != job.owner_id or snapshot.packet_id != job.job_id:
        raise PermissionError("packet snapshot is not accessible")
    bundle = job.document_bundle
    artifacts = _load_document_artifacts(bundle, artifact_loader)
    document_ids = {
        document.filename: document.document_id or document.segment_id or document.filename
        for document in (bundle.documents if bundle else ())
    }
    documents = tuple(
        ReviewDocument(
            document_id=document.document_id or document.segment_id or document.filename,
            title=document.title or document.filename,
            role=_enum_value(document.role),
            extraction_state=("confirmed" if document.reviewer_confirmed else "machine extracted"),
            pages=tuple(sorted(set(document.page_range)))
            or tuple(page for page, _ in _page_text(artifacts.get(document.segment_id or document.filename))),
            page_text=_page_text(artifacts.get(document.segment_id or document.filename)),
            source_href=_packet_review_document_correction_href_for_document(
                document.filename,
                job=job,
            ),
        )
        for document in sorted(bundle.documents if bundle else [], key=lambda item: item.segment_id or item.filename)
    )
    facts = list(bundle.declaration_facts.all_facts()) if bundle else []
    goods_fact_ids = {
        id(fact) for line in (bundle.declaration_facts.goods.lines if bundle else []) for fact in line.facts()
    }
    reviewer_confirmed_fact_keys = frozenset(
        command.target_id
        for command in (job.packet_review_command_log.commands if job.packet_review_command_log is not None else ())
        if command.command_type is ReviewCommandType.CORRECT_FACT
    )
    headers = tuple(
        _review_fact(
            fact,
            artifacts=artifacts,
            reviewed_values=snapshot.reviewed_values,
            document_ids=document_ids,
            reviewer_confirmed_fact_keys=reviewer_confirmed_fact_keys,
        )
        for fact in sorted(facts, key=lambda item: item.key)
        if id(fact) not in goods_fact_ids
    )
    deleted_review_row_ids: set[str] = set()
    for command in job.packet_review_command_log.commands if job.packet_review_command_log is not None else ():
        if command.command_type is ReviewCommandType.DELETE_GOODS_ROW:
            deleted_review_row_ids.add(command.target_id)
        elif command.command_type in {
            ReviewCommandType.ADD_GOODS_ROW,
            ReviewCommandType.EDIT_GOODS_ROW,
            ReviewCommandType.REOPEN_GOODS_ROW,
            ReviewCommandType.PROMOTE_CANDIDATE,
        }:
            deleted_review_row_ids.discard(command.target_id)
    extracted_rows = {
        line.line_id: ReviewRow(
            line_id=line.line_id,
            values=tuple(
                _review_fact(
                    fact,
                    artifacts=artifacts,
                    reviewed_values=snapshot.reviewed_values,
                    document_ids=document_ids,
                    reviewer_confirmed_fact_keys=reviewer_confirmed_fact_keys,
                )
                for fact in line.facts()
            ),
            warning="; ".join(item.reason for item in line.missing_source_warnings),
        )
        for line in (bundle.declaration_facts.goods.lines if bundle else [])
        if line.line_id not in deleted_review_row_ids
    }
    for row in snapshot.reviewed_rows:
        extracted_rows[row.line_id] = _reviewed_row(row, extracted_rows.get(row.line_id))
    rows = tuple(extracted_rows[key] for key in sorted(extracted_rows))
    candidate_rows = (
        _review_candidate_rows(
            bundle,
            artifacts=artifacts,
            document_ids=document_ids,
            command_log=job.packet_review_command_log,
        )
        if get_config().schema_extraction_enabled
        else ()
    )
    approval_gate = build_material_approval_gate(job)
    readiness = job.domain_readiness
    blocker_ids = tuple(sorted(item.issue_id for item in approval_gate.blockers if item.severity == "blocking"))
    review_ids = tuple(sorted(item.issue_id for item in approval_gate.blockers if item.severity == "review"))
    domain_statuses = tuple(
        f"{_enum_value(state.dimension)}: {_enum_value(state.status)}"
        for state in (readiness.dimensions if readiness else ())
    )
    invoice_relationship_link_types = {
        "adjusts_invoice_value",
        "independent_invoice",
        "possible_invoice_representation",
        "represents_same_invoice_transaction",
    }
    reviewed_links = snapshot.reviewed_links
    invoice_relationships = tuple(
        ReviewInvoiceRelationship(
            link_id=item.link_id,
            source_entity_id=item.source_entity_id,
            target_entity_id=item.target_entity_id,
            relationship={
                "adjusts_invoice_value": InvoiceRelationshipDecision.CREDIT_DEBIT_RELATION.value,
                "independent_invoice": InvoiceRelationshipDecision.INDEPENDENT_INVOICE.value,
                "represents_same_invoice_transaction": InvoiceRelationshipDecision.SAME_TRANSACTION.value,
            }.get(item.link_type, item.link_type),
            decision=_enum_value(item.decision),
        )
        for item in reviewed_links
        if item.link_type in invoice_relationship_link_types
    )
    charge_allocations = tuple(
        ReviewChargeAllocation(
            charge_entity_id=result.charge_entity_id,
            field_key=result.field_key,
            source_amount=(
                f"{result.source_amount.canonical or result.source_amount.raw_token} "
                f"{result.source_amount.currency or '[currency missing]'}"
                if result.source_amount is not None
                else "[source amount missing]"
            ),
            candidates=tuple(
                ReviewAllocationCandidate(
                    target_entity_id=allocation.target_entity_id,
                    amount=(
                        f"{allocation.amount.canonical or allocation.amount.raw_token} "
                        f"{allocation.amount.currency or '[currency missing]'}"
                    ),
                )
                for allocation in result.candidate_allocations
            ),
            review_reason=result.review_reason,
        )
        for result in snapshot.reviewed_charge_allocations
        if _enum_value(result.decision) == "needs_review" and result.candidate_allocations
    )
    conflicts: list[str] = []
    if bundle:
        conflicts.extend(
            f"{item.field_key}: {item.suggested_reviewer_action}" for item in bundle.entity_graph.conflicts
        )
    conflicts.extend(f"Link {item.link_id}: {_enum_value(item.decision)}" for item in reviewed_links)
    conflicts.extend(
        f"Allocation {result.charge_entity_id}: needs_review · "
        + ", ".join(
            f"{allocation.target_entity_id}="
            f"{allocation.amount.canonical or allocation.amount.raw_token} "
            f"{allocation.amount.currency or '[currency missing]'}"
            for allocation in result.candidate_allocations
        )
        for result in snapshot.reviewed_charge_allocations
        if _enum_value(result.decision) == "needs_review" and result.candidate_allocations
    )
    log = job.packet_review_command_log
    audit = tuple(
        f"Revision {index}: {_enum_value(command.command_type)} · {command.target_id} · {command.reason}"
        for index, command in enumerate(log.commands if log else (), start=1)
    )
    stale = tuple(sorted({_enum_value(artifact.kind) for artifact in job.derived_snapshot_artifacts if artifact.stale}))
    status = approval_gate.status.value
    customs_output_variances = tuple(
        build_customs_output_variances(
            bundle.prior_customs_outputs,
            source_values=_current_source_customs_values(bundle),
            system_values=_current_system_customs_values(job),
        )
        if bundle is not None
        else ()
    )
    decisions = build_packet_review_decisions(job)
    decision_history = build_packet_review_decision_history(job)
    return PacketReviewSurface(
        packet_id=job.job_id,
        revision=log.revision if log else snapshot.command_log_position,
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        readiness=status,
        is_approved=ledger.active_approval is not None,
        approval_blockers=tuple(
            ReviewApprovalBlocker(
                issue_id=item.issue_id,
                severity=item.severity,
                blocks_stage=item.blocks_stage,
                message=item.message,
                suggested_action=item.suggested_action,
                field_key=item.field_key,
                affected_ids=item.affected_ids,
                focus_href=_approval_blocker_focus_href(item, document_ids),
                override_allowed=item.override_allowed,
            )
            for item in approval_gate.blockers
        ),
        decisions=decisions,
        decision_history=decision_history,
        blocker_ids=blocker_ids,
        review_issue_ids=review_ids,
        domain_statuses=domain_statuses,
        documents=documents,
        header_facts=headers,
        candidate_rows=candidate_rows,
        rows=rows,
        invoice_relationships=invoice_relationships,
        charge_allocations=charge_allocations,
        customs_output_variances=customs_output_variances,
        conflict_labels=tuple(sorted(conflicts)),
        stale_domains=stale,
        audit_labels=audit,
    )


def _approval_blocker_focus_href(
    blocker: MaterialApprovalBlocker,
    document_ids: dict[str, str],
) -> str:
    """Return the closest stable source/row target for one approval blocker."""

    if blocker.document_id:
        document_id = document_ids.get(blocker.document_id, blocker.document_id)
        return f"#source-{_review_fragment(document_id)}-page-{blocker.page_number or 1}"
    line_id = next(
        (item for item in blocker.affected_ids if item and item not in {blocker.field_key, blocker.document_id}),
        "",
    )
    if blocker.field_key == "goods.line_items" and line_id:
        return f"#line-{_review_fragment(line_id)}"
    return "#invoice-review-grid"


def _review_candidate_rows(
    bundle: DocumentBundle | None,
    *,
    artifacts: dict[str, OcrLayoutArtifact],
    document_ids: dict[str, str],
    command_log: PacketReviewCommandLog | None,
) -> tuple[ReviewCandidateRow, ...]:
    """Build machine-candidate rows without promoting them into reviewed state."""

    if bundle is None:
        return ()
    extraction = bundle.invoice_line_extraction
    visible_candidates = tuple(candidate for candidate in extraction.candidates if candidate.candidate_id) or tuple(
        candidate for candidate in bundle.goods_candidates if candidate.candidate_id
    )
    inventory_by_candidate = {
        candidate_id: item
        for item in extraction.row_inventory
        for candidate_id in (*item.candidate_ids, *item.conflicting_candidate_ids)
    }
    fusion_by_candidate = {
        candidate_id: item
        for item in extraction.fusion_inputs
        for candidate_id in (
            item.candidate.candidate_id,
            *item.output_candidate_ids,
        )
        if candidate_id
    }
    alternatives_by_candidate: dict[str, list[str]] = {}
    for alternative in extraction.candidate_alternatives:
        alternatives_by_candidate.setdefault(alternative.selected_candidate_id, []).append(
            _candidate_summary(alternative.candidate)
        )
    issues_by_candidate: dict[str, list[str]] = {}
    for issue in extraction.coverage.issues:
        labels = issue.affected_candidate_ids or tuple(candidate.candidate_id for candidate in visible_candidates)
        for candidate_id in labels:
            issues_by_candidate.setdefault(candidate_id, []).append(f"{issue.code}: {issue.suggested_action}")
    commands = tuple(command_log.commands if command_log else ())
    rows: list[ReviewCandidateRow] = []
    for candidate in sorted(visible_candidates, key=lambda item: item.candidate_id):
        inventory = inventory_by_candidate.get(candidate.candidate_id)
        fusion = fusion_by_candidate.get(candidate.candidate_id)
        sources = _candidate_source_links(
            candidate,
            artifacts=artifacts,
            document_ids=document_ids,
        )
        rows.append(
            ReviewCandidateRow(
                candidate_id=candidate.candidate_id,
                source_row_id=(
                    inventory.source_row_id if inventory is not None else _candidate_source_row_label(candidate)
                ),
                source_sequence=inventory.source_sequence if inventory is not None else None,
                source_kind=(fusion.source_kind if fusion is not None else _candidate_source_kind(candidate)),
                strategy_name=(fusion.strategy_name if fusion is not None else candidate.strategy_name),
                confidence=candidate.confidence,
                disposition=(
                    inventory.disposition
                    if inventory is not None
                    else fusion.disposition
                    if fusion is not None
                    else "candidate"
                ),
                values=_candidate_review_facts(candidate, sources),
                alternatives=tuple(sorted(alternatives_by_candidate.get(candidate.candidate_id, ()))),
                coverage_issues=tuple(sorted(issues_by_candidate.get(candidate.candidate_id, ()))),
                review_state=_candidate_review_state(candidate.candidate_id, commands),
            )
        )
    return tuple(rows)


def _candidate_review_facts(
    candidate: GoodsLineCandidate,
    sources: tuple[SourceLink, ...],
) -> tuple[ReviewFact, ...]:
    """Return source-linked material fields for one machine candidate."""

    has_exact_source = any(
        source.page_number is not None
        and any(
            (
                source.row_number is not None,
                source.line_number is not None,
                source.character_span is not None,
                source.polygon is not None,
            )
        )
        for source in sources
    )
    values = (
        ("description", "Description", candidate.description, "printed"),
        ("quantity", "Quantity", _exact_display(candidate.exact_quantity, candidate.quantity), "printed"),
        ("unit", "Unit", candidate.unit or "", "printed"),
        (
            "unit_price",
            "Unit price",
            _exact_display(candidate.exact_unit_price, candidate.unit_price, candidate.currency),
            _enum_value(candidate.unit_price_origin),
        ),
        (
            "line_value",
            "Line value",
            _exact_display(candidate.exact_value, candidate.value, candidate.currency),
            _enum_value(candidate.line_value_origin),
        ),
        ("currency", "Currency", candidate.currency, "printed"),
        ("origin_country", "Origin country", candidate.origin_country or "", "printed"),
    )
    return tuple(
        ReviewFact(
            field_key=field_key,
            label=label,
            value=value,
            confidence=candidate.confidence,
            sources=sources,
            state=(
                "ambiguous"
                if candidate.requires_confirmation or (sources and not has_exact_source)
                else "confirmed"
                if has_exact_source
                else "missing"
            ),
            value_origin=origin
            if origin in {"printed", "calculated", "inferred", "missing", "reviewer"}
            else "printed",
        )
        for field_key, label, value, origin in values
        if value
    )


def _candidate_source_links(
    candidate: GoodsLineCandidate,
    *,
    artifacts: dict[str, OcrLayoutArtifact],
    document_ids: dict[str, str],
) -> tuple[SourceLink, ...]:
    links: list[SourceLink] = []
    for provenance in candidate.provenance:
        document_id = provenance.source_document_id or document_ids.get(
            provenance.source_document, provenance.source_document
        )
        artifact = artifacts.get(provenance.source_segment_id or provenance.source_document)
        span = None
        polygon = None
        table_id = provenance.table_id
        if artifact is not None:
            needle = provenance.excerpt.strip()
            start = artifact.normalized_text.casefold().find(needle.casefold()) if needle else -1
            if start >= 0:
                span = (start, start + len(needle))
            page = next(
                (item for item in artifact.pages if item.page_number == (provenance.page_number or 1)),
                None,
            )
            if page is not None:
                bbox, inferred_table = _matching_bbox(page, needle)
                polygon = _normalized_polygon(bbox, page.width, page.height)
                table_id = table_id or inferred_table
        links.append(
            SourceLink(
                document_id=document_id,
                document_label=provenance.source_document,
                page_number=provenance.page_number,
                field_key=provenance.field_path or f"line_items[{candidate.candidate_id}]",
                excerpt=provenance.excerpt,
                character_span=span,
                polygon=polygon,
                table_id=table_id,
                row_number=provenance.row_number,
                line_number=provenance.line_number,
                observation_ids=tuple(provenance.observation_ids or candidate.observation_ids),
            )
        )
    return tuple(links)


def _candidate_source_row_label(candidate: GoodsLineCandidate) -> str:
    provenance = candidate.provenance[0] if candidate.provenance else None
    if provenance is None:
        return f"candidate:{candidate.candidate_id}:row:unknown"
    document = provenance.source_document_id or provenance.source_document or "unknown"
    return f"{document}:page:{provenance.page_number or 'unknown'}:row:{provenance.row_number or 'unknown'}"


def _candidate_source_kind(candidate: GoodsLineCandidate) -> str:
    if not candidate.provenance:
        return "unknown"
    return candidate.provenance[0].source_type or "unknown"


def _candidate_summary(candidate: GoodsLineCandidate) -> str:
    value = _exact_display(candidate.exact_value, candidate.value, candidate.currency)
    return f"Alternative: {candidate.description}" + (f" · {value}" if value else "")


def _candidate_review_state(
    candidate_id: str,
    commands: tuple[PacketReviewCommand, ...],
) -> str:
    state = "candidate"
    for command in commands:
        if candidate_id not in {command.target_id, *command.affected_ids}:
            continue
        if command.command_type is ReviewCommandType.REJECT_CANDIDATE:
            state = "rejected"
        elif command.command_type is ReviewCommandType.PROMOTE_CANDIDATE:
            state = "promoted"
        elif command.command_type in {
            ReviewCommandType.EDIT_CANDIDATE_FIELD,
            ReviewCommandType.SPLIT_CANDIDATE,
            ReviewCommandType.JOIN_ROW_FRAGMENTS,
        }:
            state = "corrected"
    return state


def _exact_display(value: object, legacy: object, currency: str = "") -> str:
    canonical = getattr(value, "canonical", None) or getattr(value, "raw_token", None)
    rendered = str(canonical if canonical is not None else legacy if legacy is not None else "")
    unit = getattr(value, "currency", None) or currency
    return f"{rendered} {unit}".strip()


def _current_source_customs_values(
    bundle: DocumentBundle,
) -> dict[PriorCustomsOutputField, object]:
    """Project current primary-source facts into prior-output comparison fields."""

    values: dict[PriorCustomsOutputField, object] = {}
    source_codes = [
        str(line.hs_code.value)
        for line in bundle.declaration_facts.goods.lines
        if line.hs_code is not None and line.hs_code.value is not None and str(line.hs_code.value).strip()
    ]
    if source_codes:
        values[PriorCustomsOutputField.COMMODITY_CODE] = ", ".join(dict.fromkeys(source_codes))
    goods_value = bundle.declaration_facts.invoice.goods_value
    if goods_value is not None:
        values[PriorCustomsOutputField.TAX_BASE] = str(goods_value.value)
    tax_amount = bundle.declaration_facts.invoice.tax_amount
    if tax_amount is not None:
        values[PriorCustomsOutputField.TAX_AMOUNT] = str(tax_amount.value)
    return values


def _current_system_customs_values(
    job: BatchJob,
) -> dict[PriorCustomsOutputField, object]:
    """Project current system decisions without falling back to prior outputs."""

    values: dict[PriorCustomsOutputField, object] = {}
    codes = [item.taric_code for item in job.items if item.taric_code]
    if codes:
        values[PriorCustomsOutputField.COMMODITY_CODE] = ", ".join(dict.fromkeys(codes))
    rates = [f"{item.duty_rate}%" for item in job.items if item.duty_rate is not None]
    if rates:
        values[PriorCustomsOutputField.DUTY_RATE] = ", ".join(dict.fromkeys(rates))
    worksheet = job.declaration_valuation_worksheet
    if worksheet is not None:
        customs_value = (
            worksheet.total_customs_value_declaration_currency
            if worksheet.total_customs_value_declaration_currency is not None
            else worksheet.total_customs_value_eur
        )
        currency = (
            worksheet.declaration_currency if worksheet.total_customs_value_declaration_currency is not None else "EUR"
        )
        values[PriorCustomsOutputField.TAX_BASE] = f"{customs_value} {currency}"
        duty_amount = (
            worksheet.total_duty_amount_declaration_currency
            if worksheet.total_duty_amount_declaration_currency is not None
            else worksheet.total_duty_amount_eur
        )
        duty_currency = (
            worksheet.declaration_currency if worksheet.total_duty_amount_declaration_currency is not None else "EUR"
        )
        if duty_amount is not None:
            values[PriorCustomsOutputField.DUTY_AMOUNT] = f"{duty_amount} {duty_currency}"
    return values


def approve_packet_after_flow_diffs(
    job: BatchJob,
    *,
    actor_id: str,
    reason: str,
) -> bool:
    """Approve the current snapshot after the agentic diffs screen is complete.

    Tries the workbench ``APPROVE_DOMAIN`` path first. When that path is still
    blocked by material issues the diffs UI does not show, bind an approval on
    a successor snapshot so classification can resume.

    Args:
        job: Batch job with an initialized packet snapshot.
        actor_id: Reviewer identity for the audit trail.
        reason: Approval reason recorded on the snapshot.

    Returns:
        True when a new approval was recorded.

    Raises:
        ValueError: When review state is missing or approval is blocked for a
            reason other than leftover workbench gate issues.
    """

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available.")
    if ledger.active_approval is not None:
        return False
    expected_revision = job.packet_review_command_log.revision if job.packet_review_command_log is not None else 0
    try:
        return append_packet_review_command(
            job,
            actor_id=actor_id,
            expected_revision=expected_revision,
            command_type=ReviewCommandType.APPROVE_DOMAIN,
            target_id="packet",
            reason=reason,
            idempotency_key=f"flow_approve:{job.job_id}:{expected_revision}:{reason}",
        )
    except ValueError as exc:
        if "packet approval is blocked" not in str(exc):
            raise
    previous = ledger.current_snapshot
    created_at = datetime.now(UTC)
    next_revision = previous.revision + 1
    successor = _unchanged_review_successor(
        previous,
        snapshot_id=f"{job.job_id}:revision:{next_revision}",
        revision=next_revision,
        command_log_position=expected_revision,
        actor_id=actor_id,
        created_at=created_at,
        resolve_issues=True,
    )
    job.packet_snapshot_ledger = ledger.add_snapshot(successor).approve(
        snapshot_id=successor.snapshot_id,
        expected_sha256=successor.content_sha256,
        actor_id=actor_id,
        owner_id=job.owner_id,
        reason=reason,
        approved_at=created_at,
    )
    return True


def append_packet_review_command(
    job: BatchJob,
    *,
    actor_id: str,
    expected_revision: int,
    command_type: ReviewCommandType,
    target_id: str,
    reason: str,
    after_value: str | None = None,
    description: str | None = None,
    quantity: str | None = None,
    unit: str | None = None,
    unit_price: str | None = None,
    unit_price_unit: str | None = None,
    line_value: str | None = None,
    currency: str | None = None,
    origin_country: str | None = None,
    package_count: str | None = None,
    net_mass: str | None = None,
    gross_mass: str | None = None,
    clear_fields: tuple[str, ...] = (),
    idempotency_key: str | None = None,
    field_key: str | None = None,
    related_target_ids: tuple[str, ...] = (),
    goods_rows: tuple[ReviewedGoodsRow, ...] = (),
    manual_entry: bool = False,
    before_value: str | None = None,
    observation_ids: tuple[str, ...] = (),
    invalidated_domains: tuple[ReviewImpactDomain, ...] = (),
    explicit_source_references: tuple[ReviewCommandSourceReference, ...] = (),
) -> bool:
    """Append a command, returning false only for an accepted identical retry."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        raise ValueError("Reviewed packet snapshot is not available.")
    previous = ledger.current_snapshot
    if previous.owner_id != job.owner_id or previous.packet_id != job.job_id:
        raise PermissionError("packet snapshot is not accessible")
    if (
        command_type in _CANDIDATE_REVIEW_COMMANDS
        and command_type is not ReviewCommandType.REJECT_CANDIDATE
        and not get_config().schema_extraction_enabled
    ):
        raise ValueError("extraction candidate review is disabled")
    log = job.packet_review_command_log or PacketReviewCommandLog(
        base_artifact_sha256=next(iter(previous.base_artifact_hashes.values()), previous.content_sha256)
    )
    candidate = _candidate_for_review(job.document_bundle, target_id)
    source_references = explicit_source_references or _candidate_command_source_references(
        job.document_bundle,
        (target_id, *related_target_ids),
    )
    if command_type is ReviewCommandType.ADD_GOODS_ROW and candidate is None and not source_references:
        manual_entry = True
    if command_type is ReviewCommandType.ACCEPT_CANDIDATE_FIELD and after_value is None:
        after_value = _candidate_field_value(candidate, field_key)
    if command_type is ReviewCommandType.EDIT_CANDIDATE_FIELD and not after_value:
        raise ValueError("candidate field correction requires a replacement value")
    if command_type is ReviewCommandType.RESOLVE_ISSUE:
        issue = next((item for item in previous.issues if item.issue_id == target_id), None)
        if issue is None:
            raise ValueError("unknown snapshot issue")
        if issue.severity == "blocking":
            raise ValueError("material blocking issues cannot be overridden")
        if not field_key or not observation_ids or not invalidated_domains:
            raise ValueError(
                "review issue override requires affected field, evidence observations, and downstream invalidation"
            )
        before_value = before_value or "unresolved"
        after_value = after_value or "acknowledged"
    is_document_inclusion_choice = command_type is ReviewCommandType.CONFIRM_DOCUMENT and field_key == "document.role"
    if is_document_inclusion_choice:
        if after_value not in {"ignore", "support"}:
            raise ValueError("document inclusion choice must be ignore or support")
        bundle = job.document_bundle
        matches = [
            record
            for record in (bundle.documents if bundle is not None else ())
            if target_id in {record.document_id, record.segment_id}
        ]
        if len(matches) != 1:
            raise ValueError("unknown packet document or segment")
        current_choice = next(
            (decision for decision in previous.reviewed_document_inclusions if decision.document_id == target_id),
            None,
        )
        if current_choice is not None and current_choice.included == (after_value == "support"):
            return False
        before_value = before_value or ("support" if current_choice is None or current_choice.included else "ignore")
    if (
        command_type is ReviewCommandType.CORRECT_FACT
        and after_value is not None
        and (field_key is None or field_key == target_id)
        and not is_intentionally_nonprojected_review_value_key(target_id)
        and job.document_bundle is not None
    ):
        projection = project_review_corrections_with_outcomes(
            job.document_bundle,
            [
                ReviewFieldCorrection(
                    field_key=target_id,
                    corrected_value=after_value,
                    reviewer_id=actor_id,
                    source_document=job.document_bundle.primary_goods_document or "",
                    correction_id=f"command-projection:{target_id}",
                )
            ],
        )
        if projection.rejected_corrections:
            raise ValueError(projection.rejected_corrections[0].reason)
    if (
        command_type
        in {
            ReviewCommandType.SPLIT_CANDIDATE,
            ReviewCommandType.JOIN_ROW_FRAGMENTS,
        }
        and goods_rows
        and source_references
    ):
        cited_observation_ids = tuple(
            dict.fromkeys(
                observation_id for reference in source_references for observation_id in reference.observation_ids
            )
        )
        goods_rows = tuple(
            item.model_copy(
                update={
                    "observation_ids": item.observation_ids or cited_observation_ids,
                }
            )
            for item in goods_rows
        )
    if idempotency_key:
        existing = next((item for item in log.commands if item.idempotency_key == idempotency_key), None)
        if existing is not None:
            same_payload = (
                existing.expected_revision == expected_revision
                and existing.command_type is command_type
                and existing.target_id == target_id
                and existing.reason == reason
                and existing.after_value == after_value
                and existing.field_key == field_key
                and existing.related_target_ids == related_target_ids
                and existing.goods_rows == goods_rows
                and existing.manual_entry is manual_entry
                and existing.before_value == before_value
                and (
                    command_type is not ReviewCommandType.LINK_GOODS_ROW_SOURCE
                    or (existing.observation_ids == observation_ids and existing.source_references == source_references)
                )
                and (
                    command_type is not ReviewCommandType.RESOLVE_ISSUE
                    or (
                        existing.observation_ids == observation_ids
                        and existing.invalidated_domains == invalidated_domains
                    )
                )
                and (
                    existing.goods_row is None
                    or existing.goods_row
                    == _updated_reviewed_goods_row(
                        existing.goods_row,
                        description=description,
                        quantity=quantity,
                        unit=unit,
                        unit_price=unit_price,
                        unit_price_unit=unit_price_unit,
                        line_value=line_value,
                        currency=currency,
                        origin_country=origin_country,
                        package_count=package_count,
                        net_mass=net_mass,
                        gross_mass=gross_mass,
                        clear_fields=clear_fields,
                    )
                )
            )
            if same_payload:
                return False
            raise ValueError("idempotency key was reused with a different payload")
    if expected_revision != log.revision:
        raise ReviewRevisionConflict(expected_revision, log.revision)
    if command_type is ReviewCommandType.APPROVE_DOMAIN:
        if target_id not in {"packet", "classification", "origin", "valuation", "duty"}:
            raise ValueError("unknown packet review domain")
        if target_id == "packet":
            approval_gate = build_material_approval_gate(job)
            if not approval_gate.can_approve:
                first = approval_gate.blockers[0] if approval_gate.blockers else None
                detail = f" First blocker: {first.issue_id}." if first is not None else ""
                raise ValueError(f"packet approval is blocked for revision {expected_revision}.{detail}")
    row = None
    candidate_allocation = None
    if command_type == ReviewCommandType.APPROVE_ALLOCATION:
        candidate_allocation = next(
            (item for item in previous.reviewed_charge_allocations if item.charge_entity_id == target_id),
            None,
        )
        if candidate_allocation is None:
            raise ValueError("unknown charge allocation")
    if command_type in {
        ReviewCommandType.ADD_GOODS_ROW,
        ReviewCommandType.EDIT_GOODS_ROW,
        ReviewCommandType.REOPEN_GOODS_ROW,
        ReviewCommandType.PROMOTE_CANDIDATE,
    }:
        prior = next((item for item in previous.reviewed_rows if item.line_id == target_id), None)
        if command_type is ReviewCommandType.PROMOTE_CANDIDATE:
            if candidate is None:
                raise ValueError("unknown extraction candidate")
            row = _reviewed_goods_row_from_candidate(candidate)
        else:
            if command_type is ReviewCommandType.EDIT_GOODS_ROW and prior is None:
                raise ValueError("The selected draft row has no reviewed source row. Add a new goods row explicitly.")
            row = _updated_reviewed_goods_row(
                prior or ReviewedGoodsRow(line_id=target_id, description=description or ""),
                description=description,
                quantity=quantity,
                unit=unit,
                unit_price=unit_price,
                unit_price_unit=unit_price_unit,
                line_value=line_value,
                currency=currency,
                origin_country=origin_country,
                package_count=package_count,
                net_mass=net_mass,
                gross_mass=gross_mass,
                clear_fields=clear_fields,
            )
    candidate_commands = {
        ReviewCommandType.PROMOTE_CANDIDATE,
        ReviewCommandType.REJECT_CANDIDATE,
        ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
        ReviewCommandType.EDIT_CANDIDATE_FIELD,
        ReviewCommandType.SPLIT_CANDIDATE,
        ReviewCommandType.MARK_NOT_FOUND,
    }
    if command_type in candidate_commands and candidate is None:
        raise ValueError("unknown extraction candidate")
    affected_ids = tuple(
        dict.fromkeys(
            (
                target_id,
                *related_target_ids,
                *(item.line_id for item in goods_rows),
                *((field_key,) if command_type is ReviewCommandType.RESOLVE_ISSUE and field_key else ()),
            )
        )
    )
    command_id = f"review:{uuid4().hex}"
    command = PacketReviewCommand(
        schema_version="packet_review_command.v2",
        command_id=command_id,
        idempotency_key=idempotency_key or command_id,
        command_type=command_type,
        actor_id=actor_id,
        occurred_at=datetime.now(UTC),
        expected_revision=expected_revision,
        reason=reason,
        target_id=target_id,
        field_key=field_key,
        affected_ids=affected_ids,
        related_target_ids=related_target_ids,
        before_value=before_value,
        after_value=after_value,
        goods_row=row,
        goods_rows=goods_rows,
        observation_ids=observation_ids
        or (
            row.observation_ids
            if row
            else candidate_allocation.observation_ids
            if candidate_allocation is not None
            else tuple(
                dict.fromkeys(
                    observation_id for reference in source_references for observation_id in reference.observation_ids
                )
            )
        ),
        source_references=source_references,
        manual_entry=manual_entry,
        invalidated_domains=invalidated_domains,
    )
    updated_log = log.append(command)
    if updated_log is log:
        return False
    if command_type == ReviewCommandType.APPROVE_DOMAIN:
        job.packet_review_command_log = updated_log
        if target_id == "packet":
            issue_stages = {item.issue_id: item.blocks_stage for item in approval_gate.blockers}
            approval_issues = tuple(
                issue.model_copy(
                    update={
                        "severity": (
                            "blocking" if issue_stages.get(issue.issue_id) == "evidence_approval" else "warning"
                        )
                    }
                )
                for issue in previous.issues
            )
            approved_snapshot = _unchanged_review_successor(
                previous,
                snapshot_id=f"{job.job_id}:revision:{updated_log.revision}",
                revision=previous.revision + 1,
                command_log_position=updated_log.revision,
                actor_id=actor_id,
                created_at=datetime.now(UTC),
                issues=approval_issues,
            )
            job.packet_snapshot_ledger = ledger.add_snapshot(approved_snapshot).approve(
                snapshot_id=approved_snapshot.snapshot_id,
                expected_sha256=approved_snapshot.content_sha256,
                actor_id=actor_id,
                owner_id=job.owner_id,
                reason=reason,
                approved_at=datetime.now(UTC),
            )
        else:
            next_snapshot = _unchanged_review_successor(
                previous,
                snapshot_id=f"{job.job_id}:revision:{updated_log.revision}",
                revision=previous.revision + 1,
                command_log_position=updated_log.revision,
                actor_id=actor_id,
                created_at=datetime.now(UTC),
            )
            job.packet_snapshot_ledger = ledger.add_snapshot(next_snapshot)
        _refresh_readiness_after_review_commands(job)
        return True
    values = dict(previous.reviewed_values)
    origin_unknown_decision = previous.origin_unknown_decision
    rows = {item.line_id: item for item in previous.reviewed_rows}
    reviewed_links = previous.reviewed_links
    reviewed_charge_allocations = previous.reviewed_charge_allocations
    reviewed_conflicts = previous.reviewed_conflicts
    reviewed_conflict_field_keys = previous.reviewed_conflict_field_keys
    reviewed_document_inclusions = {item.document_id: item for item in previous.reviewed_document_inclusions}
    if command_type == ReviewCommandType.APPROVE_ALLOCATION and candidate_allocation is not None:
        reviewed_charge_allocations = tuple(
            approve_candidate_allocation(
                item,
                entities=previous.reviewed_entities,
                links=previous.reviewed_links,
                reviewer_command_id=command.command_id,
            )
            if item.charge_entity_id == target_id
            else item
            for item in reviewed_charge_allocations
        )
    if command_type == ReviewCommandType.SET_INVOICE_RELATIONSHIP:
        relationship = InvoiceRelationshipDecision(str(after_value))
        if not any(link.link_id == target_id for link in reviewed_links):
            raise ValueError("unknown invoice relationship link")
        reviewed_links = tuple(
            review_invoice_relationship(
                link,
                relationship=relationship,
                reviewer_command_id=command.command_id,
            )
            if link.link_id == target_id
            else link
            for link in reviewed_links
        )
    corrected_fact_keys: set[str] = set()
    if command_type == ReviewCommandType.CORRECT_FACT and after_value is not None:
        values[target_id] = after_value
        if target_id == "country.origin_country":
            origin_unknown_decision = None
        corrected_fact_keys.add(target_id)
        reviewed_conflicts = tuple(conflict for conflict in reviewed_conflicts if conflict.field_key != target_id)
        reviewed_conflict_field_keys = tuple(
            field_key for field_key in reviewed_conflict_field_keys if field_key != target_id
        )
    if is_document_inclusion_choice:
        reviewed_document_inclusions[target_id] = ReviewedDocumentInclusionDecision(
            document_id=target_id,
            included=after_value == "support",
            actor_id=actor_id,
            reason=reason,
            command_id=command.command_id,
        )
    elif (
        command_type
        in {
            ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
            ReviewCommandType.EDIT_CANDIDATE_FIELD,
        }
        and after_value is not None
    ):
        values[f"line_items[{target_id}].{field_key}"] = after_value
    elif command_type in {
        ReviewCommandType.ADD_GOODS_ROW,
        ReviewCommandType.EDIT_GOODS_ROW,
        ReviewCommandType.REOPEN_GOODS_ROW,
        ReviewCommandType.PROMOTE_CANDIDATE,
    }:
        if row is not None:
            rows[target_id] = row
            if (
                command_type is ReviewCommandType.EDIT_GOODS_ROW
                and description is not None
                and len(previous.reviewed_rows) == 1
            ):
                corrected_fact_keys.add("goods.description")
                reviewed_conflicts = tuple(
                    conflict for conflict in reviewed_conflicts if conflict.field_key != "goods.description"
                )
                reviewed_conflict_field_keys = tuple(
                    field_key for field_key in reviewed_conflict_field_keys if field_key != "goods.description"
                )
    elif command_type is ReviewCommandType.LINK_GOODS_ROW_SOURCE:
        prior = rows.get(target_id)
        if prior is None:
            raise ValueError("unknown reviewed goods row")
        if not command.observation_ids or not command.source_references:
            raise ValueError("source linking requires immutable source evidence")
        rows[target_id] = prior.model_copy(update={"observation_ids": tuple(command.observation_ids)})
    elif command_type is ReviewCommandType.MARK_ORIGIN_UNKNOWN:
        values.pop("country.origin_country", None)
        origin_unknown_decision = OriginUnknownDecision(
            actor_id=actor_id,
            reason=reason,
            command_id=command.command_id,
        )
    elif command_type == ReviewCommandType.DELETE_GOODS_ROW or command_type == ReviewCommandType.REJECT_CANDIDATE:
        rows.pop(target_id, None)
    elif command_type == ReviewCommandType.SPLIT_CANDIDATE:
        rows.pop(target_id, None)
        rows.update({item.line_id: item for item in goods_rows})
    elif command_type == ReviewCommandType.JOIN_ROW_FRAGMENTS:
        for line_id in (target_id, *related_target_ids):
            rows.pop(line_id, None)
        rows.update({item.line_id: item for item in goods_rows})
    reviewed_missing_information = set(previous.reviewed_missing_information)
    if command_type == ReviewCommandType.MARK_NOT_FOUND:
        reviewed_missing_information.add(f"line_items[{target_id}].{field_key}")
    issues = previous.issues
    if command_type in {ReviewCommandType.RESOLVE_ISSUE, ReviewCommandType.DISMISS_ISSUE}:
        issues = tuple(
            item.model_copy(update={"resolved": True}) if item.issue_id == target_id else item for item in issues
        )
    if corrected_fact_keys:
        corrected_conflict_issue_ids = {
            issue.issue_id
            for issue in (job.document_validation_report.issues if job.document_validation_report is not None else ())
            if issue.field_key in corrected_fact_keys and issue.issue_id.startswith("bundle_conflict:")
        }
        issues = tuple(
            issue.model_copy(update={"resolved": True}) if issue.issue_id in corrected_conflict_issue_ids else issue
            for issue in issues
        )
    if (
        command_type == ReviewCommandType.APPROVE_ALLOCATION
        and candidate_allocation is not None
        and candidate_allocation.review_reason == "legacy_allocation_requires_revalidation"
        and not any(
            item.decision.value == "needs_review" and item.review_reason == "legacy_allocation_requires_revalidation"
            for item in reviewed_charge_allocations
        )
    ):
        issues = tuple(
            item.model_copy(update={"resolved": True})
            if item.issue_id.startswith("migration:legacy-charge-allocation:")
            else item
            for item in issues
        )
    previous_row_ids = {item.line_id for item in previous.reviewed_rows}
    reviewed_rows = tuple(
        [rows[item.line_id] for item in previous.reviewed_rows if item.line_id in rows]
        + [rows[line_id] for line_id in sorted(rows) if line_id not in previous_row_ids]
    )
    current = ReviewedPacketSnapshot.build(
        snapshot_id=f"{job.job_id}:revision:{len(ledger.snapshots)}",
        packet_id=job.job_id,
        owner_id=job.owner_id,
        revision=len(ledger.snapshots),
        base_artifact_hashes=previous.base_artifact_hashes,
        command_log_position=updated_log.revision,
        reviewed_values=values,
        reviewed_rows=reviewed_rows,
        line_set_snapshot=(
            previous.line_set_snapshot
            if reviewed_rows == previous.reviewed_rows
            else line_set_snapshot_from_reviewed_rows(reviewed_rows)
        ),
        reviewed_entities=previous.reviewed_entities,
        reviewed_links=reviewed_links,
        reviewed_charge_allocations=reviewed_charge_allocations,
        reviewed_conflicts=reviewed_conflicts,
        reviewed_conflict_field_keys=reviewed_conflict_field_keys,
        reviewed_document_roles=previous.reviewed_document_roles,
        reviewed_document_inclusions=tuple(reviewed_document_inclusions.values()),
        reviewed_missing_information=tuple(sorted(reviewed_missing_information)),
        reviewed_ocr_draft=(
            previous.reviewed_ocr_draft
            if {row.line_id for row in reviewed_rows} == {row.line_id for row in previous.reviewed_rows}
            else None
        ),
        origin_unknown_decision=origin_unknown_decision,
        issues=issues,
        schema_versions=previous.schema_versions,
        actor_id=actor_id,
        created_at=datetime.now(UTC),
    )
    invalidation = invalidate_for_snapshot_change(previous, current, tuple(job.derived_snapshot_artifacts))
    job.packet_review_command_log = updated_log
    job.packet_snapshot_ledger = ledger.add_snapshot(current)
    job.derived_snapshot_artifacts = [*invalidation.stale_artifacts, *invalidation.reusable_artifacts]
    if previous.reviewed_rows != current.reviewed_rows:
        job.invalidate_decision_outputs(reason="Reviewed goods rows changed.")
    derivation_event = _line_set_derivation_event(command, previous)
    if derivation_event is not None and all(
        existing.event_id != derivation_event.event_id for existing in job.line_set_change_events
    ):
        job.line_set_change_events.append(derivation_event)
    _rerun_review_validation(job, command)
    _refresh_readiness_after_review_commands(job)
    return True


def _candidate_for_review(
    bundle: DocumentBundle | None,
    candidate_id: str,
) -> GoodsLineCandidate | None:
    if bundle is None:
        return None
    candidates = tuple(bundle.invoice_line_extraction.candidates) + tuple(bundle.goods_candidates)
    return next(
        (candidate for candidate in candidates if candidate.candidate_id == candidate_id),
        None,
    )


def _candidate_command_source_references(
    bundle: DocumentBundle | None,
    candidate_ids: tuple[str, ...],
) -> tuple[ReviewCommandSourceReference, ...]:
    """Return exact immutable source coordinates for candidate commands."""

    references: list[ReviewCommandSourceReference] = []
    seen: set[tuple[object, ...]] = set()
    for candidate_id in candidate_ids:
        candidate = _candidate_for_review(bundle, candidate_id)
        if candidate is None:
            continue
        for provenance in candidate.provenance:
            document_id = provenance.source_document_id or provenance.source_document
            if (
                not document_id
                or provenance.page_number is None
                or not any(
                    (
                        provenance.row_number is not None,
                        provenance.line_number is not None,
                    )
                )
            ):
                continue
            reference = ReviewCommandSourceReference(
                document_id=document_id,
                segment_id=provenance.source_segment_id,
                page_number=provenance.page_number,
                table_id=provenance.table_id,
                row_number=provenance.row_number,
                line_number=provenance.line_number,
                observation_ids=tuple(provenance.observation_ids or candidate.observation_ids),
            )
            identity = (
                reference.document_id,
                reference.segment_id,
                reference.page_number,
                reference.table_id,
                reference.row_number,
                reference.line_number,
            )
            if identity not in seen:
                seen.add(identity)
                references.append(reference)
    return tuple(references)


def _candidate_field_value(
    candidate: GoodsLineCandidate | None,
    field_key: str | None,
) -> str | None:
    if candidate is None or not field_key:
        return None
    values = {
        "description": candidate.description,
        "quantity": _exact_display(candidate.exact_quantity, candidate.quantity),
        "unit": candidate.unit or "",
        "unit_price": _exact_display(candidate.exact_unit_price, candidate.unit_price, candidate.currency),
        "line_value": _exact_display(candidate.exact_value, candidate.value, candidate.currency),
        "currency": candidate.currency,
        "origin_country": candidate.origin_country or "",
    }
    value = values.get(field_key)
    return value if value else None


def _reviewed_goods_row_from_candidate(candidate: GoodsLineCandidate) -> ReviewedGoodsRow:
    """Build a reviewed row only after an explicit candidate promotion command."""

    return ReviewedGoodsRow(
        line_id=candidate.candidate_id,
        description=candidate.description,
        quantity=candidate.exact_quantity,
        unit=candidate.unit,
        unit_price=candidate.exact_unit_price,
        unit_price_unit=candidate.unit_price_unit,
        unit_price_origin=candidate.unit_price_origin,
        line_value=candidate.exact_value,
        line_value_origin=candidate.line_value_origin,
        currency=candidate.currency or None,
        origin_country=candidate.origin_country,
        observation_ids=tuple(candidate.observation_ids),
    )


def _rerun_review_validation(
    job: BatchJob,
    command: PacketReviewCommand,
) -> None:
    """Re-run invoice coverage and document validation after a review mutation."""

    bundle = job.document_bundle
    if bundle is None:
        return
    extraction = bundle.invoice_line_extraction
    evaluation_input = extraction.coverage_evaluation_input
    if evaluation_input is not None:
        evaluation_input = _project_review_coverage_input(
            evaluation_input,
            extraction=extraction,
            command=command,
        )
        evaluation = evaluate_invoice_line_coverage(evaluation_input)
        canonical_input = canonicalize_invoice_coverage_evaluation_input(
            evaluation_input,
            evaluation,
        )
        payload = extraction.model_dump(mode="python", exclude={"content_sha256"})
        payload.update(
            {
                "schema_version": "invoice_line_extraction_result.v2",
                "migration_issue_codes": [],
                "candidates": list(evaluation.candidates),
                "row_inventory": list(evaluation.row_inventory),
                "coverage": evaluation.coverage,
                "coverage_evaluation_input": canonical_input,
                "requested_keys": list(evaluation.requested_keys),
                "not_found_keys": list(evaluation.not_found_keys),
                "unresolved_keys": list(evaluation.unresolved_keys),
                "status": evaluation.coverage.status,
                "state": evaluation.coverage.line_state,
                "coverage_invariants_passed": evaluation.coverage_invariants_passed,
                "unresolved_gaps": list(evaluation.coverage.unresolved_gap_codes),
            }
        )
        bundle.invoice_line_extraction = InvoiceLineExtractionResult.model_validate(payload)
    ledger = job.packet_snapshot_ledger
    effective_bundle = (
        project_reviewed_packet(bundle, ledger.current_snapshot) if ledger is not None and ledger.snapshots else bundle
    )
    from customs_assistant.batch.document_intelligence.fact_resolution import reviewed_fact_selections

    report = DocumentValidationEngine().validate(
        effective_bundle,
        selected_values=reviewed_fact_selections(
            job.packet_review_command_log,
            ledger.current_snapshot if ledger and ledger.snapshots else None,
        ),
    )
    from customs_assistant.batch.document_intelligence.packet_consistency import review_current_packet

    job.packet_consistency_report = review_current_packet(
        effective_bundle,
        job.packet_consistency_report,
        evidence_changed=True,
    )
    job.document_validation_report = report
    job.packet_review_summary = build_packet_review_summary(report)
    job.packet_review_queue = rebuild_review_queue_after_validation(
        report,
        job.packet_review_queue,
    )


def _project_review_coverage_input(
    evaluation_input: InvoiceCoverageEvaluationInput,
    *,
    extraction: InvoiceLineExtractionResult,
    command: PacketReviewCommand,
) -> InvoiceCoverageEvaluationInput:
    """Project one typed reviewer command into the replayable EXTRACT-006 input."""

    prior_coverage = extraction.coverage
    candidates = canonicalize_invoice_coverage_replay_candidates(
        evaluation_input.candidates,
        prior_coverages=(prior_coverage,),
    )
    explicit_not_found = set(evaluation_input.explicit_not_found_keys)
    required_fields = set(evaluation_input.required_line_fields)
    material_fields = set(evaluation_input.material_line_fields)

    if command.command_type in {
        ReviewCommandType.ACCEPT_CANDIDATE_FIELD,
        ReviewCommandType.EDIT_CANDIDATE_FIELD,
    }:
        candidates = [
            _reviewed_candidate_field_value(candidate, command)
            if candidate.candidate_id == command.target_id
            else candidate
            for candidate in candidates
        ]
    elif command.command_type is ReviewCommandType.MARK_NOT_FOUND:
        candidates = [
            _clear_reviewed_candidate_field(candidate, command.field_key)
            if candidate.candidate_id == command.target_id
            else candidate
            for candidate in candidates
        ]
        field_key = command.field_key or ""
        explicit_not_found.add(f"line_items[{command.target_id}].{field_key}")
        material_fields.add(field_key)
    elif command.command_type is ReviewCommandType.PROMOTE_CANDIDATE:
        candidates = [
            candidate.model_copy(
                update={
                    "requires_confirmation": False,
                    "verification_status": FieldVerificationVerdict.CONFIRMED,
                    "unit_price_origin": (
                        FieldValueOrigin.REVIEWER
                        if candidate.exact_unit_price is not None
                        else candidate.unit_price_origin
                    ),
                    "strategy_name": "reviewer_correction",
                    "strategy_reason": command.reason,
                },
                deep=True,
            )
            if candidate.candidate_id == command.target_id
            else candidate
            for candidate in candidates
        ]
    # Rejection, split, and join commands change only reviewed snapshot rows.
    # Replaying the unchanged machine inventory keeps every candidate visible
    # and avoids inventing replacement stable IDs for reviewer-authored rows.

    return evaluation_input.model_copy(
        update={
            "candidates": tuple(candidates),
            "row_inventory": evaluation_input.row_inventory,
            "explicit_not_found_keys": tuple(sorted(explicit_not_found)),
            "required_line_fields": tuple(sorted(required_fields)),
            "material_line_fields": tuple(sorted(material_fields)),
            "prior_gap_codes": tuple(
                filter_recomputable_invoice_coverage_gaps(
                    getattr(extraction, "unresolved_gaps", ()),
                )
            ),
            "legacy_coverage": prior_coverage,
            "legacy_coverage_invariants_passed": getattr(
                extraction,
                "coverage_invariants_passed",
                False,
            ),
        },
        deep=True,
    )


def _reviewed_candidate_field_value(
    candidate: GoodsLineCandidate,
    command: PacketReviewCommand,
) -> GoodsLineCandidate:
    """Return a source-linked candidate projection with one reviewed field."""

    field_key = command.field_key or ""
    raw_value = command.after_value or ""
    update: dict[str, object] = {
        "strategy_name": "reviewer_correction",
        "strategy_reason": command.reason,
    }
    if field_key == "description":
        if not raw_value.strip():
            raise ValueError("reviewed description must not be empty")
        update["description"] = raw_value.strip()
    elif field_key == "quantity":
        exact = _reviewed_exact_number(raw_value)
        update.update(exact_quantity=exact, quantity=float(exact.value))
    elif field_key == "unit":
        if not raw_value.strip():
            raise ValueError("reviewed unit must not be empty")
        update["unit"] = raw_value.strip()
    elif field_key == "unit_price":
        exact = _reviewed_exact_number(raw_value, currency=candidate.currency or None)
        update.update(
            exact_unit_price=exact,
            unit_price=float(exact.value),
            unit_price_origin=FieldValueOrigin.REVIEWER,
        )
    elif field_key == "line_value":
        exact = _reviewed_exact_number(raw_value, currency=candidate.currency or None)
        update.update(exact_value=exact, value=float(exact.value))
    elif field_key == "currency":
        currency = normalize_iso_currency_code(raw_value)
        if currency is None:
            raise ValueError("reviewed currency must be a supported ISO 4217 code")
        update.update(
            currency=currency,
            exact_unit_price=(
                candidate.exact_unit_price.model_copy(update={"currency": currency})
                if candidate.exact_unit_price is not None
                else None
            ),
            exact_value=(
                candidate.exact_value.model_copy(update={"currency": currency})
                if candidate.exact_value is not None
                else None
            ),
        )
    elif field_key == "origin_country":
        if not raw_value.strip():
            raise ValueError("reviewed origin country must not be empty")
        update["origin_country"] = raw_value.strip().upper()
    else:
        raise ValueError("unsupported candidate field correction")
    return candidate.model_copy(update=update, deep=True)


def _reviewed_exact_number(
    raw_value: str,
    *,
    currency: str | None = None,
) -> ExactCustomsNumber:
    """Parse one reviewer-confirmed exact number without binary float input."""

    token = raw_value.strip()
    if currency and token.upper().endswith(f" {currency}"):
        token = token[: -(len(currency) + 1)].strip()
    exact = ExactCustomsNumber.parse(token, locale="en", currency=currency)
    if exact.value is None or not exact.value.is_finite():
        raise ValueError("reviewed number is ambiguous")
    return exact


def _optional_reviewed_exact_number(
    raw_value: str | None,
    *,
    currency: str | None = None,
) -> ExactCustomsNumber | None:
    """Parse an optional reviewer numeric field without inventing zeroes."""

    if raw_value is None or not raw_value.strip():
        return None
    return _reviewed_exact_number(raw_value, currency=currency)


def _updated_reviewed_goods_row(
    row: ReviewedGoodsRow,
    *,
    description: str | None,
    quantity: str | None,
    unit: str | None,
    unit_price: str | None,
    line_value: str | None,
    currency: str | None,
    origin_country: str | None,
    package_count: str | None,
    net_mass: str | None,
    gross_mass: str | None,
    clear_fields: tuple[str, ...] = (),
    unit_price_unit: str | None = None,
) -> ReviewedGoodsRow:
    """Apply all editable grid fields to one immutable reviewed row."""

    supported_clear_fields = {"package_count", "net_mass", "gross_mass"}
    requested_clear_fields = set(clear_fields)
    if requested_clear_fields - supported_clear_fields:
        raise ValueError("unsupported reviewed goods-row clear field")
    normalized_currency = (
        normalize_iso_currency_code(currency) if currency is not None and currency.strip() else row.currency
    )
    if currency is not None and currency.strip() and normalized_currency is None:
        raise ValueError("reviewed currency must be a supported ISO 4217 code")
    cleared_fields = set(row.cleared_fields)
    values_by_field = {
        "package_count": package_count,
        "net_mass": net_mass,
        "gross_mass": gross_mass,
    }
    for field_name, value in values_by_field.items():
        if field_name in requested_clear_fields:
            cleared_fields.add(field_name)
        elif value is not None:
            cleared_fields.discard(field_name)
    updates: dict[str, object] = {
        "description": description.strip() if description is not None else row.description,
        "quantity": (_optional_reviewed_exact_number(quantity) if quantity is not None else row.quantity),
        "unit": (unit.strip() or None) if unit is not None else row.unit,
        "unit_price_unit": unit_price_unit.strip() if unit_price_unit is not None else row.unit_price_unit,
        "unit_price": (
            _optional_reviewed_exact_number(unit_price, currency=normalized_currency)
            if unit_price is not None
            else row.unit_price
        ),
        "line_value": (
            _optional_reviewed_exact_number(line_value, currency=normalized_currency)
            if line_value is not None
            else row.line_value
        ),
        "currency": normalized_currency,
        "origin_country": (
            origin_country.strip().upper() or None if origin_country is not None else row.origin_country
        ),
        "package_count": (
            None
            if "package_count" in requested_clear_fields
            else package_count.strip() or None
            if package_count is not None
            else row.package_count
        ),
        "net_mass": (
            None
            if "net_mass" in requested_clear_fields
            else net_mass.strip() or None
            if net_mass is not None
            else row.net_mass
        ),
        "gross_mass": (
            None
            if "gross_mass" in requested_clear_fields
            else gross_mass.strip() or None
            if gross_mass is not None
            else row.gross_mass
        ),
        "cleared_fields": tuple(sorted(cleared_fields)),
    }
    if not str(updates["description"]).strip():
        raise ValueError("reviewed description must not be empty")
    for key in ("unit_price", "line_value"):
        number = updates[key]
        if isinstance(number, ExactCustomsNumber) and normalized_currency:
            updates[key] = number.model_copy(update={"currency": normalized_currency})
    return row.model_copy(update=updates)


def _clear_reviewed_candidate_field(
    candidate: GoodsLineCandidate,
    field_key: str | None,
) -> GoodsLineCandidate:
    """Clear only the field explicitly reviewed as absent from the source row."""

    updates: dict[str, object]
    if field_key == "description":
        updates = {"description": ""}
    elif field_key == "quantity":
        updates = {"quantity": None, "exact_quantity": None}
    elif field_key == "unit":
        updates = {"unit": None}
    elif field_key == "unit_price":
        updates = {"unit_price": None, "exact_unit_price": None}
    elif field_key == "line_value":
        updates = {"value": None, "exact_value": None}
    elif field_key == "currency":
        updates = {
            "currency": "",
            "exact_unit_price": (
                candidate.exact_unit_price.model_copy(update={"currency": None})
                if candidate.exact_unit_price is not None
                else None
            ),
            "exact_value": (
                candidate.exact_value.model_copy(update={"currency": None})
                if candidate.exact_value is not None
                else None
            ),
        }
    elif field_key == "origin_country":
        updates = {"origin_country": None}
    else:
        raise ValueError("unsupported candidate not-found field")
    updates.update(
        strategy_name="reviewer_correction",
        strategy_reason="Reviewer marked the source field not found.",
    )
    return candidate.model_copy(update=updates, deep=True)


def _line_set_derivation_event(
    command: PacketReviewCommand,
    previous: ReviewedPacketSnapshot,
) -> LineSetChangeEvent | None:
    """Translate attributable row add/drop commands into line-set audit events."""

    previous_ids = {row.line_id for row in previous.reviewed_rows}
    if command.command_type is ReviewCommandType.SPLIT_CANDIDATE:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.SPLIT,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            source_line_ids=(command.target_id,),
            result_line_ids=tuple(row.line_id for row in command.goods_rows),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    if command.command_type is ReviewCommandType.JOIN_ROW_FRAGMENTS:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.MERGE,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            source_line_ids=(command.target_id, *command.related_target_ids),
            result_line_ids=tuple(row.line_id for row in command.goods_rows),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    if command.command_type is ReviewCommandType.ADD_GOODS_ROW and command.target_id not in previous_ids:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.RECOVERY,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            result_line_ids=(command.target_id,),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    if command.command_type is ReviewCommandType.PROMOTE_CANDIDATE:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.RECOVERY,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            result_line_ids=(command.target_id,),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    if command.command_type is ReviewCommandType.REOPEN_GOODS_ROW and command.target_id not in previous_ids:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.RECOVERY,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            result_line_ids=(command.target_id,),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    if command.command_type is ReviewCommandType.DELETE_GOODS_ROW and command.target_id in previous_ids:
        return LineSetChangeEvent(
            event_id=f"line-set:{command.command_id}",
            change_type=LineSetChangeType.DROP,
            from_stage=LineSetStage.EXTRACTION,
            to_stage=LineSetStage.REVIEW,
            source_line_ids=(command.target_id,),
            actor_id=command.actor_id,
            reason=command.reason,
            occurred_at=command.occurred_at,
        )
    return None


def _unchanged_review_successor(
    previous: ReviewedPacketSnapshot,
    *,
    snapshot_id: str,
    revision: int,
    command_log_position: int,
    actor_id: str,
    created_at: datetime,
    resolve_issues: bool = False,
    issues: tuple[SnapshotIssue, ...] | None = None,
) -> ReviewedPacketSnapshot:
    """Copy typed reviewed content into the next approval-only revision."""

    return ReviewedPacketSnapshot.build(
        snapshot_id=snapshot_id,
        packet_id=previous.packet_id,
        owner_id=previous.owner_id,
        revision=revision,
        base_artifact_hashes=dict(previous.base_artifact_hashes),
        command_log_position=command_log_position,
        reviewed_values=dict(previous.reviewed_values),
        reviewed_rows=previous.reviewed_rows,
        line_set_snapshot=previous.line_set_snapshot,
        reviewed_entities=previous.reviewed_entities,
        reviewed_links=previous.reviewed_links,
        reviewed_charge_allocations=previous.reviewed_charge_allocations,
        reviewed_conflicts=previous.reviewed_conflicts,
        reviewed_conflict_field_keys=previous.reviewed_conflict_field_keys,
        reviewed_document_roles=previous.reviewed_document_roles,
        reviewed_document_inclusions=previous.reviewed_document_inclusions,
        reviewed_missing_information=previous.reviewed_missing_information,
        reviewed_ocr_draft=previous.reviewed_ocr_draft,
        origin_unknown_decision=previous.origin_unknown_decision,
        issues=issues
        if issues is not None
        else (
            tuple(issue.model_copy(update={"resolved": True}) for issue in previous.issues)
            if resolve_issues
            else previous.issues
        ),
        schema_versions=dict(previous.schema_versions),
        actor_id=actor_id,
        created_at=created_at,
    )


def _refresh_readiness_after_review_commands(job: BatchJob) -> None:
    """Keep a current fail-closed aggregate after review changes or approvals."""

    from customs_assistant.batch.domain_readiness import (
        DomainReadinessState,
        ReadinessDimension,
        ReadinessStatus,
        build_readiness_aggregate,
    )

    ledger = job.packet_snapshot_ledger
    log = job.packet_review_command_log
    if ledger is None or not ledger.snapshots:
        return
    snapshot = ledger.current_snapshot
    commands = list(log.commands if log else ())
    latest_command = commands[-1] if commands else None
    last_mutation = max(
        (
            index
            for index, command in enumerate(commands)
            if command.command_type is not ReviewCommandType.APPROVE_DOMAIN
        ),
        default=-1,
    )
    dimension_by_target = {
        "classification": (ReadinessDimension.CLASSIFICATION,),
        "origin": (ReadinessDimension.ORIGIN,),
        "valuation": (ReadinessDimension.VALUATION,),
        "duty": (ReadinessDimension.DUTY,),
        "packet": (ReadinessDimension.PACKET_COMPLETENESS, ReadinessDimension.REVIEW),
    }
    states_by_dimension: dict[ReadinessDimension, DomainReadinessState] = {}
    prior = job.domain_readiness
    if (
        latest_command is not None
        and latest_command.command_type is ReviewCommandType.APPROVE_DOMAIN
        and prior is not None
    ):
        states_by_dimension.update(
            {
                state.dimension: state.model_copy(
                    update={
                        "input_snapshot_id": snapshot.snapshot_id,
                        "input_snapshot_sha256": snapshot.content_sha256,
                    }
                )
                for state in prior.dimensions
            }
        )
    approved: dict[ReadinessDimension, PacketReviewCommand] = {}
    for command in commands[last_mutation + 1 :]:
        if command.command_type is not ReviewCommandType.APPROVE_DOMAIN:
            continue
        for dimension in dimension_by_target.get(command.target_id, ()):
            approved[dimension] = command
    states_by_dimension.update(
        {
            dimension: DomainReadinessState(
                dimension=dimension,
                status=ReadinessStatus.READY,
                check_version=f"packet_review_command:{command.command_id}",
                input_snapshot_id=snapshot.snapshot_id,
                input_snapshot_sha256=snapshot.content_sha256,
            )
            for dimension, command in approved.items()
        }
    )
    job.domain_readiness = build_readiness_aggregate(
        packet_id=job.job_id,
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        states=states_by_dimension.values(),
    )


def _review_fact(
    fact: object,
    *,
    artifacts: dict[str, OcrLayoutArtifact],
    reviewed_values: dict[str, str],
    document_ids: dict[str, str],
    reviewer_confirmed_fact_keys: frozenset[str],
) -> ReviewFact:
    anchors = getattr(fact, "anchors", ())
    sources = tuple(
        _source_link(
            fact,
            anchor,
            artifacts.get(anchor.source_document),
            document_id=(
                getattr(anchor, "source_document_id", "")
                or document_ids.get(anchor.source_document, anchor.source_document)
            ),
            document_label=anchor.source_document,
        )
        for anchor in anchors
        if anchor.source_document
    )
    ambiguous = bool(
        getattr(fact, "requires_confirmation", False)
        or getattr(fact, "contradictions", ())
        or getattr(fact, "missing_source_warnings", ())
    )
    reviewed_value = reviewed_values.get(fact.key)
    reviewer_confirmed = fact.key in reviewer_confirmed_fact_keys
    if reviewer_confirmed:
        state = "confirmed"
    elif ambiguous:
        state = "ambiguous"
    elif sources:
        state = "confirmed"
    else:
        state = "missing"
    return ReviewFact(
        field_key=fact.key,
        label=fact.label or fact.key.replace("_", " ").title(),
        value=(reviewed_value if reviewed_value is not None else _review_value_text(getattr(fact, "value", None))),
        confidence=fact.confidence,
        sources=sources,
        state=state,
        value_origin=_enum_value(getattr(fact, "value_origin", "printed")),
    )


def _review_value_text(value: object) -> str:
    """Return a concise human-readable value without leaking parser dictionaries."""

    if value is None:
        return ""
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        value = model_dump(mode="python")
    if isinstance(value, Mapping):
        for key in (
            "parsed_date",
            "canonical",
            "normalized",
            "display_value",
            "amount",
            "value",
            "raw_date",
        ):
            candidate = value.get(key)
            if candidate is not None and candidate != "":
                return _review_value_text(candidate)
        return "; ".join(
            f"{str(key).replace('_', ' ').title()}: {item_text}"
            for key, item in value.items()
            if item is not None and item is not False and (item_text := _review_value_text(item))
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return "; ".join(item_text for item in value if (item_text := _review_value_text(item)))
    if isinstance(value, str):
        stripped = value.strip()
        if len(stripped) <= 4096 and stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = ast.literal_eval(stripped)
            except (SyntaxError, ValueError):
                parsed = None
            if isinstance(parsed, Mapping):
                return _review_value_text(parsed)
        return value
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    return str(value)


def _reviewed_row(row: ReviewedGoodsRow, extracted: ReviewRow | None) -> ReviewRow:
    source_by_key = {fact.field_key: fact.sources for fact in extracted.values} if extracted else {}
    values = (
        ReviewFact(
            field_key="goods.description",
            label="Description",
            value=row.description,
            sources=source_by_key.get("goods.description", ()),
            state="confirmed" if row.observation_ids else "ambiguous",
            value_origin="reviewer",
        ),
    )
    return ReviewRow(
        line_id=row.line_id, values=values, warning=extracted.warning if extracted else "Reviewer-added row"
    )


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _load_document_artifacts(
    bundle: object,
    loader: Callable[[str], OcrLayoutArtifact] | None,
) -> dict[str, OcrLayoutArtifact]:
    if bundle is None or loader is None:
        return {}
    loaded: dict[str, OcrLayoutArtifact] = {}
    for document in bundle.documents:
        key = document.segment_id or document.filename
        for artifact_id in document.source_artifact_ids:
            try:
                artifact = loader(artifact_id)
            except (OSError, ValueError):
                continue
            loaded[key] = artifact
            loaded[document.filename] = artifact
            if document.segment_id:
                loaded[document.segment_id] = artifact
            break
    return loaded


def _page_text(artifact: OcrLayoutArtifact | None) -> tuple[tuple[int, str], ...]:
    if artifact is None:
        return ()
    return tuple(
        (
            page.page_number,
            "\n".join(block.text for block in page.blocks if block.text).strip() or artifact.normalized_text,
        )
        for page in sorted(artifact.pages, key=lambda item: item.page_number)
    )


def _source_link(
    fact: object,
    anchor: object,
    artifact: OcrLayoutArtifact | None,
    *,
    document_id: str,
    document_label: str,
) -> SourceLink:
    span = None
    polygon = None
    table_id = getattr(anchor, "table_id", None)
    if artifact is not None:
        needle = (anchor.excerpt or str(fact.value or "")).strip()
        start = artifact.normalized_text.casefold().find(needle.casefold()) if needle else -1
        if start >= 0:
            span = (start, start + len(needle))
        page = next(
            (item for item in artifact.pages if item.page_number == (anchor.page_number or 1)),
            None,
        )
        if page is not None:
            bbox, inferred_table = _matching_bbox(page, needle)
            polygon = _normalized_polygon(bbox, page.width, page.height)
            table_id = table_id or inferred_table
    return SourceLink(
        document_id=document_id,
        document_label=document_label,
        page_number=anchor.page_number,
        field_key=fact.key,
        excerpt=anchor.excerpt,
        character_span=span,
        polygon=polygon,
        table_id=table_id,
    )


def _matching_bbox(page: object, needle: str) -> tuple[OcrBoundingBox | None, str | None]:
    folded = needle.casefold()
    for table in page.tables:
        for cell in table.cells:
            cell_text = cell.text.casefold().strip()
            if folded and cell_text and (folded in cell_text or cell_text in folded):
                return cell.bbox, table.table_id
    for block in page.blocks:
        block_text = block.text.casefold().strip()
        if folded and block_text and (folded in block_text or block_text in folded):
            return block.bbox, None
    return None, None


def _normalized_polygon(
    bbox: OcrBoundingBox | None,
    width: float,
    height: float,
) -> tuple[tuple[float, float], ...] | None:
    if bbox is None or width <= 0 or height <= 0:
        return None
    x0, x1 = sorted((max(0.0, bbox.x0), min(width, bbox.x1)))
    y0, y1 = sorted((max(0.0, bbox.y0), min(height, bbox.y1)))
    if x1 <= x0 or y1 <= y0:
        return None
    return (
        (x0 / width, y0 / height),
        (x1 / width, y0 / height),
        (x1 / width, y1 / height),
        (x0 / width, y1 / height),
    )
