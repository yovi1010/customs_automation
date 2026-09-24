"""Issue-focused backend review queue for document packet workflows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.document_intelligence.review_corrections import (
    MAX_CORRECTION_SOURCE_EXCERPT_CHARS,
    HumanCorrectionEvent,
    HumanCorrectionType,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    PACKET_REVIEW_ISSUE_SECTION_ORDER,
    PacketReviewIssueSection,
    route_packet_review_issue,
    stable_packet_review_issue_code,
)
from customs_assistant.core.models import CustomsMetadataValue

if TYPE_CHECKING:
    from customs_assistant.batch.document_intelligence.packet_consistency import (
        PacketConsistencyReport,
    )
    from customs_assistant.batch.document_intelligence.validation import (
        DocumentValidationIssue,
        DocumentValidationReport,
        DocumentValidationSeverity,
    )
    from customs_assistant.core.models import CustomsMetadataValue


ReviewQueueSeverity = Literal["blocking", "review_required", "info"]
ReviewQueueItemStatus = Literal[
    "open",
    "accepted",
    "corrected",
    "rejected",
    "ignored",
    "resolved",
]
ReviewQueueSourceType = Literal[
    "validation",
    "ocr_quality",
    "triage_disagreement",
    "document_checklist",
    "field_verification",
    "packet_consistency",
]
MAX_REVIEW_QUEUE_EVIDENCE_SNIPPET_CHARS = MAX_CORRECTION_SOURCE_EXCERPT_CHARS


class ReviewQueueSourceReference(BaseModel):
    """Source location supporting a review queue item.

    Args:
        document: Source document filename or stable document reference.
        page_range: One-based source pages when known.
        field_key: Field or fact key supported by this reference.
        line_id: Declaration or extraction line identifier when applicable.
    """

    document: str = ""
    page_range: list[int] = Field(default_factory=list)
    field_key: str = ""
    line_id: str = ""
    observation_ids: list[str] = Field(default_factory=list)


class ReviewQueueEvidenceOption(BaseModel):
    """One source-bound value offered for a canonical review decision."""

    option_id: str
    value: CustomsMetadataValue = None
    source_reference: ReviewQueueSourceReference
    safe_excerpt: str = ""


class ReviewQueueItem(BaseModel):
    """One issue-focused packet review queue item.

    Args:
        issue_id: Stable issue identifier carried from the source issue.
        source_type: Source system that produced the issue.
        severity: Whether this item blocks or requires human review.
        section: Stable packet review section for grouping.
        title: Short reviewer-facing title.
        message: Reviewer-facing detail.
        affected_documents: Source documents affected by the issue.
        field_keys: Affected declaration or document field keys.
        evidence_snippets: Short source-backed evidence snippets.
        source_references: Structured source references for audit review.
        suggested_action: Suggested human reviewer action.
        status: Human review workflow status for this queue item.
    """

    issue_id: str
    source_type: ReviewQueueSourceType = "validation"
    severity: ReviewQueueSeverity
    section: PacketReviewIssueSection
    title: str
    message: str
    affected_documents: list[str] = Field(default_factory=list)
    field_keys: list[str] = Field(default_factory=list)
    evidence_snippets: list[str] = Field(default_factory=list)
    source_references: list[ReviewQueueSourceReference] = Field(default_factory=list)
    evidence_options: list[ReviewQueueEvidenceOption] = Field(default_factory=list)
    suggested_action: str = ""
    status: ReviewQueueItemStatus = "open"
    blocks_stage: Literal["none", "evidence_approval", "decision", "filing_export"] | None = None
    related_issue_ids: tuple[str, ...] = ()
    confirmation_id: str = ""
    confirmation_reason: str = ""

    @field_validator("evidence_snippets", mode="before")
    @classmethod
    def bound_evidence_snippets(cls, value: object) -> list[str]:
        """Keep queue evidence snippets bounded for audit and export output."""

        return _bounded_evidence_snippets(value)


class ReviewQueueSection(BaseModel):
    """Review queue items grouped under one stable section.

    Args:
        section: Stable packet review section.
        item_count: Number of items in this section.
        items: Review queue items for the section.
    """

    section: PacketReviewIssueSection
    item_count: int = Field(default=0, ge=0)
    items: list[ReviewQueueItem] = Field(default_factory=list)


class ReviewQueue(BaseModel):
    """Serializable packet-level issue queue.

    Args:
        items: Review queue items ordered by severity, section, and source order.
        sections: Items grouped into stable non-empty sections.
        blocking_count: Number of blocking queue items.
        review_required_count: Number of review-required queue items.
        info_count: Number of informational queue items.
    """

    items: list[ReviewQueueItem] = Field(default_factory=list)
    sections: list[ReviewQueueSection] = Field(default_factory=list)
    blocking_count: int = Field(default=0, ge=0)
    review_required_count: int = Field(default=0, ge=0)
    info_count: int = Field(default=0, ge=0)


class _ChecklistStatus(StrEnum):
    """Checklist status values that should surface in the queue."""

    MISSING = "missing"
    AMBIGUOUS = "ambiguous"


_SEVERITY_ORDER: dict[ReviewQueueSeverity, int] = {
    "blocking": 0,
    "review_required": 1,
    "info": 2,
}
_SECTION_INDEX = {
    section: index for index, section in enumerate(PACKET_REVIEW_ISSUE_SECTION_ORDER)
}
_TOTAL_FIELD_KEYS = {
    "invoice.goods_value",
    "invoice.tax_amount",
    "invoice.discount_amount",
    "invoice.total_amount",
    "goods.line_value",
    "goods.line.value",
}
_ORIGIN_FIELD_KEYS = {
    "country.origin_country",
    "country.destination_country",
    "country.dispatch_country",
    "country.manufacturer_country",
    "origin.claimed_origin",
}
_DOCUMENT_CHECKLIST_SECTIONS = {
    "commercial_invoice": PacketReviewIssueSection.PRIMARY_INVOICE,
    "packing_list": PacketReviewIssueSection.PACKING,
    "transport_document": PacketReviewIssueSection.TRANSPORT,
    "origin_proof": PacketReviewIssueSection.ORIGIN,
    "customs_declaration": PacketReviewIssueSection.OTHER,
    "freight_invoice": PacketReviewIssueSection.VALUATION,
    "technical_sheet": PacketReviewIssueSection.INVOICE_FACTS,
}
_STATUS_BY_ACTION: dict[HumanCorrectionType, ReviewQueueItemStatus] = {
    "accept": "accepted",
    "edit": "corrected",
    "reject": "rejected",
    "ignore_issue": "ignored",
    "resolve_issue": "resolved",
}


def build_review_queue(
    validation_report: DocumentValidationReport | None = None,
    *,
    packet_consistency_report: PacketConsistencyReport | None = None,
    packet_document_checklist: object | None = None,
    field_verification_batches: Iterable[object] | None = None,
) -> ReviewQueue:
    """Build a unified packet review queue from reviewable issue sources.

    Args:
        validation_report: Existing document validation report, when available.
        packet_consistency_report: Optional packet consistency report to queue.
        packet_document_checklist: Optional packet document checklist object.
            When omitted, a ``document_checklist`` attached to the validation
            report is used if present.
        field_verification_batches: Optional field-verifier batches exposing
            review issues.

    Returns:
        Serializable review queue ordered by severity, section, and source order.
    """

    indexed_items: list[tuple[int, ReviewQueueItem]] = []

    def add(item: ReviewQueueItem) -> None:
        indexed_items.append((len(indexed_items), item))

    if validation_report is not None:
        for issue in validation_report.issues:
            add(_item_from_validation_issue(issue))
        if packet_document_checklist is None:
            packet_document_checklist = getattr(
                validation_report,
                "document_checklist",
                None,
            )

    for item in _items_from_document_checklist(packet_document_checklist):
        add(item)

    for item in _items_from_field_verification_batches(field_verification_batches):
        add(item)

    for item in _items_from_packet_consistency_report(packet_consistency_report):
        add(item)

    deduped_items = _dedupe_review_queue_items(indexed_items)
    sorted_items = [
        item
        for _, item in sorted(
            deduped_items,
            key=_review_queue_item_sort_key,
        )
    ]
    return ReviewQueue(
        items=sorted_items,
        sections=_review_queue_sections(sorted_items),
        blocking_count=sum(1 for item in sorted_items if item.severity == "blocking"),
        review_required_count=sum(
            1 for item in sorted_items if item.severity == "review_required"
        ),
        info_count=sum(1 for item in sorted_items if item.severity == "info"),
    )


def rebuild_review_queue_after_validation(
    validation_report: DocumentValidationReport,
    previous_queue: ReviewQueue | None,
) -> ReviewQueue:
    """Rebuild queue state from current validation without hiding live blockers.

    A submitted edit remains provisional for blocking issues until revalidation
    removes them. Explicit resolutions and source-backed corrections remain
    attached to review-only issues, whose underlying source discrepancy is
    expected to remain present after the reviewer chooses the authoritative value.
    """

    current_queue = build_review_queue(validation_report)
    if previous_queue is None:
        return current_queue
    previous_by_id = {item.issue_id: item for item in previous_queue.items}
    updated_items: list[ReviewQueueItem] = []
    for item in current_queue.items:
        previous = previous_by_id.get(item.issue_id)
        status: ReviewQueueItemStatus = "open"
        if (
            previous is not None
            and item.severity != "blocking"
            and previous.status
            in {"accepted", "corrected", "rejected", "ignored", "resolved"}
        ):
            status = previous.status
        updated_items.append(item.model_copy(update={"status": status}))
    return current_queue.model_copy(
        update={
            "items": updated_items,
            "sections": _review_queue_sections(updated_items),
        }
    )


def apply_review_queue_action(
    queue: ReviewQueue,
    *,
    issue_id: str,
    action: HumanCorrectionType,
    correction_id: str,
    packet_id: str = "",
    corrected_value: CustomsMetadataValue = None,
    reason: str = "",
    user_id: str | None = None,
) -> tuple[ReviewQueue, HumanCorrectionEvent]:
    """Apply one reviewer action to a queue item and build an audit event.

    Args:
        queue: Current packet review queue.
        issue_id: Stable queue issue identifier to update.
        action: Reviewer action being applied.
        correction_id: Stable event identifier supplied by the caller.
        packet_id: Packet or job identifier for the audit event.
        corrected_value: Reviewer-supplied replacement value for edit actions.
        reason: Reviewer-supplied reason for ignore actions.
        user_id: Reviewer/session identifier when available.

    Returns:
        Updated queue plus the corresponding human correction event.

    Raises:
        ValueError: If the issue, action, or required action payload is invalid.
    """

    issue_id = issue_id.strip()
    if not issue_id:
        raise ValueError("Review queue issue_id is required.")
    if action not in _STATUS_BY_ACTION:
        raise ValueError(f"Unsupported review queue action: {action}")

    reason = reason.strip()
    if action == "ignore_issue" and len(reason) < 3:
        raise ValueError("Ignoring an issue requires a short reason.")
    if action == "edit" and not _has_action_value(corrected_value):
        raise ValueError("Correcting a review queue item requires a corrected value.")

    item = next((candidate for candidate in queue.items if candidate.issue_id == issue_id), None)
    if item is None:
        raise ValueError(f"Review queue issue not found: {issue_id}")

    new_status = _STATUS_BY_ACTION[action]
    updated_item = item.model_copy(update={"status": new_status})
    updated_items = [
        updated_item if candidate.issue_id == issue_id else candidate
        for candidate in queue.items
    ]
    updated_queue = queue.model_copy(
        update={
            "items": updated_items,
            "sections": _review_queue_sections(updated_items),
            "blocking_count": sum(
                1 for candidate in updated_items if candidate.severity == "blocking"
            ),
            "review_required_count": sum(
                1
                for candidate in updated_items
                if candidate.severity == "review_required"
            ),
            "info_count": sum(
                1 for candidate in updated_items if candidate.severity == "info"
            ),
        }
    )
    event = HumanCorrectionEvent(
        correction_id=correction_id,
        packet_id=packet_id,
        filename=_event_filename(item),
        field_key=(item.field_keys[0] if item.field_keys else item.issue_id),
        old_value={"status": item.status, "title": item.title},
        new_value=_event_new_value(
            action=action,
            status=new_status,
            corrected_value=corrected_value,
            reason=reason,
        ),
        correction_type=action,
        issue_id=item.issue_id,
        source_excerpt=item.evidence_snippets[0] if item.evidence_snippets else None,
        user_id=user_id,
    )
    return updated_queue, event


def _item_from_validation_issue(issue: DocumentValidationIssue) -> ReviewQueueItem:
    """Return one queue item copied from a validation issue."""

    source_type = _source_type_from_validation_issue(issue)
    section = _section_for_validation_issue(issue)
    source_references = _validation_source_references(issue)
    affected_documents = _ordered_unique(
        [issue.document, *(reference.document for reference in source_references)]
    )
    field_keys = _ordered_unique(
        [issue.field_key, *(reference.field_key for reference in source_references)]
    )
    evidence_options = [
        ReviewQueueEvidenceOption(
            option_id=option.option_id,
            value=option.value,
            source_reference=ReviewQueueSourceReference(
                document=option.document,
                page_range=list(option.page_range),
                field_key=option.field_key,
                line_id=option.line_id,
                observation_ids=list(option.observation_ids),
            ),
            safe_excerpt=option.safe_excerpt,
        )
        for option in issue.evidence_options
    ]
    return ReviewQueueItem(
        issue_id=issue.issue_id,
        source_type=source_type,
        severity=_severity_value(issue.severity),
        section=section,
        title=_title_from_issue(issue.issue_id, source_type=source_type),
        message=issue.message,
        affected_documents=affected_documents,
        field_keys=field_keys,
        evidence_snippets=list(issue.evidence_snippets),
        source_references=source_references,
        evidence_options=evidence_options,
        suggested_action=issue.suggested_action,
        blocks_stage=issue.blocks_stage,
        related_issue_ids=issue.related_issue_ids,
        confirmation_id=issue.confirmation_id,
        confirmation_reason=issue.confirmation_reason,
    )


def _source_type_from_validation_issue(
    issue: DocumentValidationIssue,
) -> ReviewQueueSourceType:
    issue_id = issue.issue_id.strip().casefold()
    field_key = issue.field_key.strip().casefold()
    if issue_id.startswith(("ocr_routing_review:", "ocr_quality:")) or field_key.startswith(
        "ocr."
    ):
        return "ocr_quality"
    if issue_id.startswith("triage_disagreement:") or field_key == "document.triage":
        return "triage_disagreement"
    if issue_id.startswith("packet_consistency:"):
        return "packet_consistency"
    if issue_id.startswith("document_checklist_"):
        return "document_checklist"
    if issue_id.startswith("field_verification:"):
        return "field_verification"
    return "validation"


def _section_for_validation_issue(
    issue: DocumentValidationIssue,
) -> PacketReviewIssueSection:
    if issue.issue_id.strip().casefold().startswith("triage_disagreement:"):
        return PacketReviewIssueSection.OTHER
    return route_packet_review_issue(issue)


def _validation_source_references(
    issue: DocumentValidationIssue,
) -> list[ReviewQueueSourceReference]:
    if not (issue.document or issue.page_range or issue.field_key):
        return []
    return [
        ReviewQueueSourceReference(
            document=issue.document,
            page_range=list(issue.page_range),
            field_key=issue.field_key,
        )
    ]


def _items_from_document_checklist(
    checklist: object | None,
) -> list[ReviewQueueItem]:
    data = _mapping_value(checklist)
    raw_items = (
        data.get("items") if data is not None else getattr(checklist, "items", None)
    )
    if not isinstance(raw_items, Iterable) or isinstance(raw_items, str | bytes):
        return []

    items: list[ReviewQueueItem] = []
    for raw_item in raw_items:
        item = _mapping_value(raw_item)
        if item is None:
            continue
        status = _text(item.get("status")).casefold()
        if status not in {status.value for status in _ChecklistStatus}:
            continue
        key = _text(item.get("key"))
        label = _text(item.get("label")) or key.replace("_", " ").title()
        issue_id = _text(item.get("issue_id")) or f"document_checklist_{status}:{key}"
        document_refs = _string_list(item.get("document_refs"))
        severity: ReviewQueueSeverity = (
            "blocking"
            if status == _ChecklistStatus.MISSING.value and key == "commercial_invoice"
            else "review_required"
        )
        message = (
            f"{label} is missing from the packet."
            if status == _ChecklistStatus.MISSING.value
            else f"{label} has multiple possible packet documents and needs confirmation."
        )
        items.append(
            ReviewQueueItem(
                issue_id=issue_id,
                source_type="document_checklist",
                severity=severity,
                section=_DOCUMENT_CHECKLIST_SECTIONS.get(
                    key,
                    PacketReviewIssueSection.OTHER,
                ),
                title=f"{label} checklist",
                message=message,
                affected_documents=document_refs,
                field_keys=["document.checklist"],
                evidence_snippets=document_refs or [f"Expected document: {label}"],
                source_references=[
                    ReviewQueueSourceReference(document=document_ref)
                    for document_ref in document_refs
                ],
                suggested_action=_text(item.get("suggested_action")),
            )
        )
    return items


def _items_from_field_verification_batches(
    batches: Iterable[object] | None,
) -> list[ReviewQueueItem]:
    if batches is None:
        return []

    items: list[ReviewQueueItem] = []
    for batch in batches:
        batch_data = _mapping_value(batch) or {}
        filename = _text(batch_data.get("filename") or getattr(batch, "filename", ""))
        raw_issues = batch_data.get("review_issues")
        if raw_issues is None:
            raw_issues = getattr(batch, "review_issues", [])
        if not isinstance(raw_issues, Iterable) or isinstance(raw_issues, str | bytes):
            continue
        for index, raw_issue in enumerate(raw_issues, 1):
            issue = _mapping_value(raw_issue)
            if issue is None:
                continue
            field_key = _text(issue.get("field_key"))
            line_index = issue.get("line_index")
            issue_id_parts = [
                "field_verification",
                filename or "document",
                field_key or "field",
            ]
            if line_index not in (None, ""):
                issue_id_parts.append(str(line_index))
            else:
                issue_id_parts.append(str(index))
            source_excerpt = _text(issue.get("source_excerpt"))
            items.append(
                ReviewQueueItem(
                    issue_id=":".join(issue_id_parts),
                    source_type="field_verification",
                    severity=_review_severity_from_text(issue.get("severity")),
                    section=_section_from_field_key(field_key),
                    title="Field verification dispute",
                    message=_text(issue.get("message"))
                    or "Field verifier found a material extraction issue.",
                    affected_documents=[filename] if filename else [],
                    field_keys=[field_key] if field_key else [],
                    evidence_snippets=[source_excerpt] if source_excerpt else [],
                    source_references=[
                        ReviewQueueSourceReference(
                            document=filename,
                            field_key=field_key,
                            line_id=str(line_index) if line_index not in (None, "") else "",
                        )
                    ],
                    suggested_action="Confirm or correct this field before declaration review.",
                )
            )
    return items


def _items_from_packet_consistency_report(
    report: PacketConsistencyReport | None,
) -> list[ReviewQueueItem]:
    if report is None:
        return []

    report_data = _mapping_value(report) or {}
    raw_issues = report_data.get("issues")
    if raw_issues is None:
        raw_issues = getattr(report, "issues", [])
    if not isinstance(raw_issues, Iterable) or isinstance(raw_issues, str | bytes):
        return []

    items: list[ReviewQueueItem] = []
    for raw_issue in raw_issues:
        issue = _mapping_value(raw_issue)
        if issue is None:
            continue
        if issue.get("materiality", "material") != "material":
            continue
        issue_id = _text(issue.get("issue_id"))
        field_keys = _string_list(issue.get("field_keys"))
        affected_documents = _string_list(issue.get("affected_documents"))
        source_references = _packet_consistency_source_references(
            issue.get("source_references")
        )
        items.append(
            ReviewQueueItem(
                issue_id=f"packet_consistency:{issue_id}",
                source_type="packet_consistency",
                severity=_review_severity_from_text(issue.get("severity")),
                section=_section_from_field_keys(field_keys),
                title="Packet consistency issue",
                message=_text(issue.get("explanation")),
                affected_documents=affected_documents
                or _ordered_unique(reference.document for reference in source_references),
                field_keys=field_keys
                or _ordered_unique(reference.field_key for reference in source_references),
                evidence_snippets=_string_list(issue.get("evidence_snippets")),
                source_references=source_references,
                suggested_action=_text(issue.get("suggested_action")),
                status=_queue_status_from_text(issue.get("status")),
            )
        )
    return items


def _packet_consistency_source_references(value: object) -> list[ReviewQueueSourceReference]:
    references: list[ReviewQueueSourceReference] = []
    raw_references = _list_value(value)
    for raw_reference in raw_references:
        reference = _mapping_value(raw_reference)
        if reference is None:
            continue
        references.append(
            ReviewQueueSourceReference(
                document=_text(reference.get("source_document")),
                page_range=_int_list(reference.get("page_range")),
                field_key=_text(reference.get("field_key")),
                line_id=_text(reference.get("line_id")),
            )
        )
    return references


def _dedupe_review_queue_items(
    indexed_items: list[tuple[int, ReviewQueueItem]],
) -> list[tuple[int, ReviewQueueItem]]:
    deduped: list[tuple[int, ReviewQueueItem]] = []
    identity_indexes: dict[
        tuple[
            str,
            str,
            tuple[str, ...],
            tuple[str, ...],
            tuple[tuple[str, tuple[int, ...], str, str], ...],
        ],
        int,
    ] = {}
    for source_index, item in indexed_items:
        identity = _review_queue_item_identity(item)
        existing_index = identity_indexes.get(identity)
        if existing_index is not None:
            existing_source_index, existing = deduped[existing_index]
            evidence_snippets = list(
                dict.fromkeys([*existing.evidence_snippets, *item.evidence_snippets])
            )
            deduped[existing_index] = (
                existing_source_index,
                existing.model_copy(update={"evidence_snippets": evidence_snippets}),
            )
            continue
        identity_indexes[identity] = len(deduped)
        deduped.append((source_index, item))
    return deduped


def _review_queue_item_identity(
    item: ReviewQueueItem,
) -> tuple[
    str,
    str,
    tuple[str, ...],
    tuple[str, ...],
    tuple[tuple[str, tuple[int, ...], str, str], ...],
]:
    """Return deterministic issue, document, field/row, and source identity."""

    references = tuple(
        sorted(
            (
                reference.document.strip().casefold(),
                tuple(reference.page_range),
                reference.field_key.strip().casefold(),
                reference.line_id.strip().casefold(),
            )
            for reference in item.source_references
        )
    )
    return (
        stable_packet_review_issue_code(item.issue_id),
        item.issue_id.partition(":")[2].strip().casefold(),
        tuple(
            sorted(
                document.strip().casefold()
                for document in item.affected_documents
            )
        ),
        tuple(sorted(field.strip().casefold() for field in item.field_keys)),
        references,
    )


def _review_queue_item_sort_key(
    indexed_item: tuple[int, ReviewQueueItem],
) -> tuple[int, int, int]:
    source_index, item = indexed_item
    return (
        _SEVERITY_ORDER[item.severity],
        _SECTION_INDEX[item.section],
        source_index,
    )


def _review_queue_sections(items: list[ReviewQueueItem]) -> list[ReviewQueueSection]:
    sections: list[ReviewQueueSection] = []
    for section in PACKET_REVIEW_ISSUE_SECTION_ORDER:
        section_items = [item for item in items if item.section == section]
        if section_items:
            sections.append(
                ReviewQueueSection(
                    section=section,
                    item_count=len(section_items),
                    items=section_items,
                )
            )
    return sections


def _severity_value(severity: DocumentValidationSeverity) -> ReviewQueueSeverity:
    return _review_severity_from_text(severity.value)


def _review_severity_from_text(value: object) -> ReviewQueueSeverity:
    text = _text(value).casefold()
    if text in {"blocking", "blocked", "error"}:
        return "blocking"
    if text in {"info", "informational"}:
        return "info"
    return "review_required"


def _queue_status_from_text(value: object) -> ReviewQueueItemStatus:
    text = _text(value).casefold()
    if text in {"accepted", "corrected", "rejected", "ignored", "resolved"}:
        return text
    return "open"


def _has_action_value(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _event_filename(item: ReviewQueueItem) -> str:
    if item.affected_documents:
        return item.affected_documents[0]
    for reference in item.source_references:
        if reference.document:
            return reference.document
    return ""


def _event_new_value(
    *,
    action: HumanCorrectionType,
    status: ReviewQueueItemStatus,
    corrected_value: CustomsMetadataValue,
    reason: str,
) -> CustomsMetadataValue:
    if action == "edit":
        return corrected_value
    if action in {"ignore_issue", "resolve_issue"} and reason:
        return {"status": status, "reason": reason}
    return {"status": status}


def _title_from_issue(
    issue_id: str,
    *,
    source_type: ReviewQueueSourceType,
) -> str:
    if source_type == "ocr_quality":
        return "OCR quality review"
    if source_type == "triage_disagreement":
        return "Document triage disagreement"
    if source_type == "packet_consistency":
        return "Packet consistency issue"
    if source_type == "document_checklist":
        return "Document checklist issue"
    if source_type == "field_verification":
        return "Field verification dispute"
    return issue_id.replace(":", " ").replace("_", " ").strip().title()


def _section_from_field_keys(field_keys: list[str]) -> PacketReviewIssueSection:
    for field_key in field_keys:
        section = _section_from_field_key(field_key)
        if section != PacketReviewIssueSection.OTHER:
            return section
    return PacketReviewIssueSection.OTHER


def _section_from_field_key(field_key: str) -> PacketReviewIssueSection:
    normalized = field_key.strip().casefold()
    if not normalized:
        return PacketReviewIssueSection.OTHER
    if normalized.startswith("invoice.") and normalized not in _TOTAL_FIELD_KEYS:
        return PacketReviewIssueSection.INVOICE_FACTS
    if normalized in _TOTAL_FIELD_KEYS:
        return PacketReviewIssueSection.TOTALS
    if normalized.startswith("party."):
        return PacketReviewIssueSection.PARTIES
    if normalized.startswith("package."):
        return PacketReviewIssueSection.PACKING
    if normalized.startswith("transport.") or normalized == "reference.transport_reference":
        return PacketReviewIssueSection.TRANSPORT
    if normalized.startswith("origin.") or normalized in _ORIGIN_FIELD_KEYS:
        return PacketReviewIssueSection.ORIGIN
    if normalized.startswith(("valuation.", "incoterm.")):
        return PacketReviewIssueSection.VALUATION
    if normalized.startswith("ocr."):
        return PacketReviewIssueSection.OCR_QUALITY
    return PacketReviewIssueSection.OTHER


def _mapping_value(value: object) -> Mapping[str, object] | None:
    if isinstance(value, Mapping):
        return value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(mode="python")
        return dumped if isinstance(dumped, Mapping) else None
    return None


def _text(value: object) -> str:
    if value is None:
        return ""
    if hasattr(value, "value"):
        value = value.value
    return str(value).strip()


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, Iterable):
        return [str(item) for item in value if item not in (None, "")]
    return [str(value)]


def _bounded_evidence_snippets(value: object) -> list[str]:
    """Return non-empty source snippets capped for audit/export safety."""

    if value is None:
        return []
    if isinstance(value, str):
        values: Iterable[object] = (value,)
    elif isinstance(value, Iterable):
        values = value
    else:
        values = (value,)

    snippets: list[str] = []
    for raw_value in values:
        snippet = _text(raw_value)
        if not snippet:
            continue
        snippets.append(
            snippet[:MAX_REVIEW_QUEUE_EVIDENCE_SNIPPET_CHARS].rstrip()
        )
    return snippets


def _list_value(value: object) -> list[object]:
    if isinstance(value, Iterable) and not isinstance(value, str | bytes | Mapping):
        return [item for item in value if item is not None]
    return []


def _int_list(value: object) -> list[int]:
    integers: list[int] = []
    for item in _list_value(value):
        try:
            integers.append(int(item))
        except (TypeError, ValueError):
            continue
    return integers


def _ordered_unique(values: Iterable[object]) -> list[str]:
    deduped: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in deduped:
            deduped.append(text)
    return deduped
