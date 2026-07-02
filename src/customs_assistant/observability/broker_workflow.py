"""Broker workflow discovery analytics with PII-safe payloads."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from customs_assistant.observability.document_ai import count_summary
from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import (
    TelemetryContext,
    TelemetrySeverity,
    TelemetryStatus,
    TelemetryValue,
)
from customs_assistant.observability.redaction import REDACTED, redact_mapping, redact_text

BROKER_WORKFLOW_EVENT_SCHEMA_VERSION = "CA-P3-041.broker_workflow_event.v1"
_SAFE_DOCUMENT_TYPE_LABELS = {
    "air_waybill",
    "atr_movement_certificate",
    "bill_of_lading",
    "bill_of_materials",
    "certificate",
    "certificate_of_origin",
    "cmr",
    "commercial_invoice",
    "customs_declaration",
    "doc",
    "docx",
    "freight_invoice",
    "image",
    "inspection_certificate",
    "invoice",
    "jpeg",
    "jpg",
    "non_manipulation_statement",
    "other",
    "packing_list",
    "payment_order",
    "pdf",
    "png",
    "proof_of_origin",
    "service_invoice",
    "supplier_declaration",
    "technical_sheet",
    "temporary_storage_declaration",
    "tif",
    "tiff",
    "transit_declaration",
    "transit_item_list",
    "transport_document",
    "unknown",
    "uploaded_document",
    "xls",
    "xlsx",
}
_DOCUMENT_TYPE_PHRASES = (
    ("atr movement certificate", "atr_movement_certificate"),
    ("a.tr movement certificate", "atr_movement_certificate"),
    ("bill of lading", "bill_of_lading"),
    ("bill of materials", "bill_of_materials"),
    ("certificate of origin", "certificate_of_origin"),
    ("commercial invoice", "commercial_invoice"),
    ("customs declaration", "customs_declaration"),
    ("freight invoice", "freight_invoice"),
    ("inspection certificate", "inspection_certificate"),
    ("non manipulation statement", "non_manipulation_statement"),
    ("non-manipulation statement", "non_manipulation_statement"),
    ("packing list", "packing_list"),
    ("payment order", "payment_order"),
    ("proof of origin", "proof_of_origin"),
    ("service invoice", "service_invoice"),
    ("supplier declaration", "supplier_declaration"),
    ("technical sheet", "technical_sheet"),
    ("temporary storage declaration", "temporary_storage_declaration"),
    ("transit declaration", "transit_declaration"),
    ("transit item list", "transit_item_list"),
    ("transport document", "transport_document"),
    ("air waybill", "air_waybill"),
    ("invoice", "invoice"),
    ("certificate", "certificate"),
)
_SAFE_EXPORT_ACTIONS = {
    "audit_pack_exported",
    "audit_workbook_exported",
    "review_workbook_downloaded",
    "review_workbook_exported",
}
_FIELD_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*$")
_LONG_NUMERIC_TOKEN_PATTERN = re.compile(r"\d{4,}")
_FILE_EXTENSION_PATTERN = re.compile(
    r"\.(?:csv|docx?|jpe?g|pdf|png|tiff?|xlsx?)\b",
    re.IGNORECASE,
)
_ADDRESS_TOKEN_PATTERN = re.compile(
    r"\b(?:address|apartment|apt|avenue|ave|blvd|boulevard|drive|dr|floor|lane|ln|road|rd|sofia|street|str|suite)\b",
    re.IGNORECASE,
)
_FEEDBACK_NOTE_FILE_TOKEN_PATTERN = re.compile(
    r"\b[^\s,;:()\"']+\.(?:csv|docx?|jpe?g|pdf|png|tiff?|xlsx?)\b",
    re.IGNORECASE,
)


class BrokerWorkflowEventName(StrEnum):
    """Analytics event names for broker workflow discovery."""

    UPLOAD_COMPLETED = "broker.upload_completed"
    DOCUMENT_TYPES_DETECTED = "broker.document_types_detected"
    MANUAL_CORRECTION = "broker.manual_correction"
    FIRST_DRAFT_READY = "broker.first_draft_ready"
    MISSING_FIELD_OBSERVED = "broker.missing_field_observed"
    STEP_ABANDONED = "broker.step_abandoned"
    BATCH_REVIEW_FEEDBACK = "broker.batch_review_feedback"
    PACKET_UPLOADED = "broker.packet_uploaded"
    PACKET_SUMMARY_READY = "broker.packet_summary_ready"
    REVIEW_CORRECTION_APPLIED = "broker.review_correction_applied"
    TARIC_OVERRIDE_APPLIED = "broker.taric_override_applied"
    REVIEW_WORKBOOK_EXPORTED = "broker.review_workbook_exported"


class BrokerWorkflowStep(StrEnum):
    """Broker workflow steps that users may abandon or correct."""

    UPLOAD = "upload"
    DOCUMENT_TRIAGE = "document_triage"
    CLASSIFICATION_REVIEW = "classification_review"
    ORIGIN_REVIEW = "origin_review"
    VALUATION_REVIEW = "valuation_review"
    DECLARATION_DRAFT = "declaration_draft"
    AUDIT_PACK_EXPORT = "audit_pack_export"


class BrokerSaveTimeAnswer(StrEnum):
    """Structured answer to whether the workflow would save broker time."""

    YES = "yes"
    NO = "no"
    UNSURE = "unsure"


class BrokerWorkbenchExtractionQuality(StrEnum):
    """Structured packet-workbench extraction quality feedback values."""

    EXCELLENT = "excellent"
    GOOD = "good"
    PARTIAL = "partial"
    POOR = "poor"
    NOT_USED = "not_used"


class BrokerFeedbackUsefulness(StrEnum):
    """Structured answer to whether a packet-workbench feature was useful."""

    USEFUL = "useful"
    PARTIALLY_USEFUL = "partially_useful"
    NOT_USEFUL = "not_useful"
    UNSURE = "unsure"
    NOT_USED = "not_used"


class BrokerPacketStatus(StrEnum):
    """PII-safe packet review status values for pilot analytics."""

    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"
    NOT_CHECKED = "not_checked"


class BrokerWorkflowEvent(BaseModel):
    """PII-safe product analytics event for broker validation.

    Args:
        event_id: Stable event identifier.
        schema_version: Event schema version.
        event_name: Analytics event name.
        occurred_at: UTC event timestamp.
        context: Correlation identifiers.
        upload_count: Number of uploaded documents or files.
        document_types: Document types only, not filenames.
        manual_correction_fields: Fields corrected by the reviewer.
        time_to_first_draft_seconds: Seconds from upload to first draft.
        missing_fields: Fields most often missing from the draft.
        abandoned_step: Workflow step where the user abandoned review.
        feedback_extraction_quality: Structured packet extraction quality feedback.
        feedback_missing_document_checks_useful: Whether missing-document checks were useful.
        feedback_tariff_grouping_useful: Whether tariff grouping was useful.
        feedback_excel_export_useful: Whether Excel export was useful.
        feedback_would_process_another_packet: Whether user would process another packet.
        feedback_correction_topics: Structured correction topics from feedback.
        would_save_time: Structured answer from broker feedback.
        packet_status: Packet review status after validation.
        document_count: Count of documents in the packet.
        issue_count: Total packet review issue count.
        blocking_issue_count: Blocking packet review issue count.
        review_issue_count: Review-required packet issue count.
        normalized_line_count: Count of normalized declaration lines.
        line_group_count: Count of deterministic tariff candidate line groups.
        manual_correction_count: Count of reviewer corrections applied.
        override_count: Count of reviewer overrides applied.
        export_action: PII-safe export action label.
        time_to_summary_seconds: Seconds from upload to packet summary readiness.
        time_to_export_seconds: Seconds from upload to review workbook export.
        taric_override_fields: Field keys affected by TARIC overrides.
        metadata: Redacted scalar metadata.
    """

    event_id: str = Field(default_factory=lambda: f"broker_evt_{uuid4().hex}")
    schema_version: str = BROKER_WORKFLOW_EVENT_SCHEMA_VERSION
    event_name: BrokerWorkflowEventName
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    context: TelemetryContext = Field(default_factory=TelemetryContext)
    upload_count: int | None = Field(default=None, ge=0)
    document_types: tuple[str, ...] = Field(default_factory=tuple)
    manual_correction_fields: tuple[str, ...] = Field(default_factory=tuple)
    time_to_first_draft_seconds: float | None = Field(default=None, ge=0)
    missing_fields: tuple[str, ...] = Field(default_factory=tuple)
    abandoned_step: BrokerWorkflowStep | None = None
    feedback_extraction_quality: BrokerWorkbenchExtractionQuality | None = None
    feedback_missing_document_checks_useful: BrokerFeedbackUsefulness | None = None
    feedback_tariff_grouping_useful: BrokerFeedbackUsefulness | None = None
    feedback_excel_export_useful: BrokerFeedbackUsefulness | None = None
    feedback_would_process_another_packet: BrokerSaveTimeAnswer | None = None
    feedback_correction_topics: tuple[str, ...] = Field(default_factory=tuple)
    feedback_note_redacted: str | None = None
    would_save_time: BrokerSaveTimeAnswer | None = None
    packet_status: BrokerPacketStatus | None = None
    document_count: int | None = Field(default=None, ge=0)
    issue_count: int | None = Field(default=None, ge=0)
    blocking_issue_count: int | None = Field(default=None, ge=0)
    review_issue_count: int | None = Field(default=None, ge=0)
    normalized_line_count: int | None = Field(default=None, ge=0)
    line_group_count: int | None = Field(default=None, ge=0)
    manual_correction_count: int | None = Field(default=None, ge=0)
    override_count: int | None = Field(default=None, ge=0)
    export_action: str | None = None
    time_to_summary_seconds: float | None = Field(default=None, ge=0)
    time_to_export_seconds: float | None = Field(default=None, ge=0)
    taric_override_fields: tuple[str, ...] = Field(default_factory=tuple)
    metadata: dict[str, TelemetryValue] = Field(default_factory=dict)

    @field_validator("document_types")
    @classmethod
    def _normalize_document_types(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _normalize_document_type_values(values)

    @field_validator(
        "missing_fields",
        "feedback_correction_topics",
    )
    @classmethod
    def _normalize_labels(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _normalize_label_values(values)

    @field_validator("manual_correction_fields", "taric_override_fields")
    @classmethod
    def _normalize_field_keys(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _normalize_field_key_values(values)

    @field_validator("feedback_note_redacted")
    @classmethod
    def _redact_feedback_note_field(cls, value: str | None) -> str | None:
        if not value:
            return None
        return _redact_feedback_note(value)

    @field_validator("packet_status", mode="before")
    @classmethod
    def _normalize_packet_status(cls, value: object) -> BrokerPacketStatus | None:
        if value is None or isinstance(value, BrokerPacketStatus):
            return value
        text = _normalize_safe_label(str(value))
        if not text:
            return None
        return BrokerPacketStatus(text)

    @field_validator("export_action")
    @classmethod
    def _normalize_export_action(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_export_action_label(value) or None

    @field_validator("metadata", mode="before")
    @classmethod
    def _redact_metadata(cls, value: object) -> dict[str, TelemetryValue]:
        if value is None:
            return {}
        return redact_mapping(value)  # type: ignore[arg-type]


def _normalize_label_values(values: tuple[str, ...]) -> tuple[str, ...]:
    normalized: list[str] = []
    for value in values:
        text = "redacted" if _has_unsafe_raw_label_tokens(value) else _normalize_safe_label(value)
        if text and text not in normalized:
            normalized.append(text)
    return tuple(normalized)


def _normalize_document_type_values(values: tuple[str, ...]) -> tuple[str, ...]:
    normalized: list[str] = []
    for value in values:
        text = _document_type_label(value)
        if text and text not in normalized:
            normalized.append(text)
    return tuple(normalized)


def _document_type_count_summary(values: tuple[str, ...]) -> str:
    return count_summary(_document_type_label(value) for value in values)


def _normalize_field_key_values(values: tuple[str, ...]) -> tuple[str, ...]:
    normalized: list[str] = []
    for value in values:
        text = _field_key_only(value)
        if text and text not in normalized:
            normalized.append(text)
    return tuple(normalized)


def _field_key_only(value: str) -> str:
    text = value.strip()
    if _is_safe_field_key(text):
        return text
    return "redacted_field"


def _document_type_label(value: str) -> str:
    text = value.strip()
    if not text:
        return ""

    candidate = _normalize_safe_label(text)
    if candidate in _SAFE_DOCUMENT_TYPE_LABELS:
        return candidate

    phrase_label = _document_type_from_known_phrase(text)
    if phrase_label is not None:
        return phrase_label

    extension_label = _document_type_from_file_extension(text)
    if extension_label is not None:
        return extension_label

    if _has_unsafe_raw_label_tokens(text):
        return "unknown"
    return "unknown"


def _document_type_from_known_phrase(value: str) -> str | None:
    normalized_text = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
    for phrase, label in _DOCUMENT_TYPE_PHRASES:
        if re.search(rf"(^|\s){re.escape(phrase)}($|\s)", normalized_text):
            return label
    return None


def _document_type_from_file_extension(value: str) -> str | None:
    match = _FILE_EXTENSION_PATTERN.search(value)
    if match is None:
        return None
    extension = match.group(0).lstrip(".").lower()
    return extension if extension in _SAFE_DOCUMENT_TYPE_LABELS else "uploaded_document"


def _normalize_export_action_label(value: str) -> str:
    candidate = _normalize_safe_label(value)
    if candidate in _SAFE_EXPORT_ACTIONS:
        return candidate
    return "other_export_action"


def _is_safe_field_key(value: str) -> bool:
    if not value or value in {"redacted", "redacted_field"}:
        return False
    if value != value.lower():
        return False
    if "." not in value and "_" not in value:
        return False
    if _has_unsafe_raw_label_tokens(value):
        return False
    return bool(_FIELD_KEY_PATTERN.fullmatch(value))


def _has_unsafe_raw_label_tokens(value: str) -> bool:
    redacted = redact_text(value)
    return (
        REDACTED in redacted
        or bool(_LONG_NUMERIC_TOKEN_PATTERN.search(value))
        or bool(_FILE_EXTENSION_PATTERN.search(value))
        or bool(_ADDRESS_TOKEN_PATTERN.search(value))
    )


def _normalize_safe_label(value: str) -> str:
    text = redact_text(value.strip()).replace(REDACTED, "redacted")
    text = text.lower().replace(" ", "_")
    return re.sub(r"[^a-z0-9_.-]+", "_", text).strip("_")


def _redact_feedback_note(value: str) -> str:
    redacted = redact_text(value)
    redacted = _FEEDBACK_NOTE_FILE_TOKEN_PATTERN.sub(REDACTED, redacted)
    return _LONG_NUMERIC_TOKEN_PATTERN.sub(REDACTED, redacted)


class BrokerReviewFeedback(BaseModel):
    """Structured feedback prompt shown after batch review.

    Args:
        extraction_quality: Structured extraction quality feedback.
        missing_document_checks_useful: Whether missing-document checks were useful.
        tariff_grouping_useful: Whether tariff grouping was useful.
        excel_export_useful: Whether Excel export was useful.
        would_process_another_packet: Whether user would process another packet.
        correction_topics: Structured topics the broker corrected.
        correction_note: Optional free-text note, redacted before persistence.
        would_save_time: Whether the user believes the workflow saves time.
    """

    extraction_quality: BrokerWorkbenchExtractionQuality | None = None
    missing_document_checks_useful: BrokerFeedbackUsefulness | None = None
    tariff_grouping_useful: BrokerFeedbackUsefulness | None = None
    excel_export_useful: BrokerFeedbackUsefulness | None = None
    would_process_another_packet: BrokerSaveTimeAnswer | None = None
    correction_topics: tuple[str, ...] = Field(default_factory=tuple)
    correction_note: str = ""
    would_save_time: BrokerSaveTimeAnswer = BrokerSaveTimeAnswer.UNSURE

    def to_event(self, *, job_id: str, session_id: str | None = None) -> BrokerWorkflowEvent:
        """Convert feedback to a redacted analytics event.

        Args:
            job_id: Batch job identifier.
            session_id: Optional session identifier.

        Returns:
            PII-safe broker workflow event.
        """

        return BrokerWorkflowEvent(
            event_name=BrokerWorkflowEventName.BATCH_REVIEW_FEEDBACK,
            context=TelemetryContext(job_id=job_id, session_id=session_id),
            feedback_extraction_quality=self.extraction_quality,
            feedback_missing_document_checks_useful=self.missing_document_checks_useful,
            feedback_tariff_grouping_useful=self.tariff_grouping_useful,
            feedback_excel_export_useful=self.excel_export_useful,
            feedback_would_process_another_packet=self.would_process_another_packet,
            feedback_correction_topics=self.correction_topics,
            feedback_note_redacted=(
                _redact_feedback_note(self.correction_note) if self.correction_note else None
            ),
            would_save_time=self.would_save_time,
        )


class BrokerWorkflowAnalyticsRepository:
    """Async SQLite persistence for broker workflow analytics events.

    Args:
        db_path: SQLite database path.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._ready = False
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Create analytics tables if needed.

        Returns:
            None.
        """

        if self._ready:
            return
        async with self._lock:
            if not self._ready:
                await asyncio.to_thread(self._initialize_sync)
                self._ready = True

    async def record_event(self, event: BrokerWorkflowEvent) -> BrokerWorkflowEvent:
        """Persist one broker workflow event.

        Args:
            event: Event to persist.

        Returns:
            Persisted event.
        """

        await self.initialize()
        await asyncio.to_thread(self._record_event_sync, event)
        return event

    async def record_feedback(
        self,
        *,
        job_id: str,
        feedback: BrokerReviewFeedback,
        session_id: str | None = None,
    ) -> BrokerWorkflowEvent:
        """Persist feedback as a broker workflow event.

        Args:
            job_id: Batch job identifier.
            feedback: Structured feedback response.
            session_id: Optional session identifier.

        Returns:
            Persisted feedback event.
        """

        return await self.record_event(feedback.to_event(job_id=job_id, session_id=session_id))

    async def list_events(self) -> list[BrokerWorkflowEvent]:
        """Return persisted broker workflow events.

        Returns:
            Events ordered by insertion.
        """

        await self.initialize()
        return await asyncio.to_thread(self._list_events_sync)

    def _initialize_sync(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS broker_workflow_events (
                    event_id TEXT PRIMARY KEY,
                    event_name TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )

    def _record_event_sync(self, event: BrokerWorkflowEvent) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO broker_workflow_events (
                    event_id, event_name, occurred_at, payload_json
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.event_name.value,
                    event.occurred_at.isoformat(),
                    event.model_dump_json(),
                ),
            )

    def _list_events_sync(self) -> list[BrokerWorkflowEvent]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT payload_json FROM broker_workflow_events ORDER BY occurred_at, event_id"
            ).fetchall()
        return [BrokerWorkflowEvent.model_validate_json(row[0]) for row in rows]


def build_broker_workflow_event(
    *,
    event_name: BrokerWorkflowEventName,
    job_id: str | None = None,
    session_id: str | None = None,
    upload_count: int | None = None,
    document_types: tuple[str, ...] = (),
    manual_correction_fields: tuple[str, ...] = (),
    time_to_first_draft_seconds: float | None = None,
    missing_fields: tuple[str, ...] = (),
    abandoned_step: BrokerWorkflowStep | None = None,
    packet_status: BrokerPacketStatus | str | None = None,
    document_count: int | None = None,
    issue_count: int | None = None,
    blocking_issue_count: int | None = None,
    review_issue_count: int | None = None,
    normalized_line_count: int | None = None,
    line_group_count: int | None = None,
    manual_correction_count: int | None = None,
    override_count: int | None = None,
    export_action: str | None = None,
    time_to_summary_seconds: float | None = None,
    time_to_export_seconds: float | None = None,
    taric_override_fields: tuple[str, ...] = (),
    metadata: dict[str, object] | None = None,
) -> BrokerWorkflowEvent:
    """Build a PII-safe broker workflow event.

    Args:
        event_name: Analytics event name.
        job_id: Optional batch job identifier.
        session_id: Optional session identifier.
        upload_count: Number of uploaded files.
        document_types: Document types, not filenames.
        manual_correction_fields: Corrected field keys.
        time_to_first_draft_seconds: Seconds until first draft generation.
        missing_fields: Missing field keys.
        abandoned_step: Step abandoned by the user.
        packet_status: Optional packet review status.
        document_count: Count of packet documents.
        issue_count: Total packet review issue count.
        blocking_issue_count: Blocking packet review issue count.
        review_issue_count: Review-required packet issue count.
        normalized_line_count: Count of normalized declaration lines.
        line_group_count: Count of tariff candidate line groups.
        manual_correction_count: Count of reviewer corrections.
        override_count: Count of reviewer overrides.
        export_action: PII-safe export action label.
        time_to_summary_seconds: Seconds until packet summary readiness.
        time_to_export_seconds: Seconds until review workbook export.
        taric_override_fields: Field keys affected by TARIC overrides.
        metadata: Optional scalar metadata redacted before use.

    Returns:
        Broker workflow event.
    """

    safe_metadata = dict(metadata or {})
    document_type_counts = _document_type_count_summary(document_types)
    if document_type_counts:
        safe_metadata["document_type_counts"] = document_type_counts

    return BrokerWorkflowEvent(
        event_name=event_name,
        context=TelemetryContext(job_id=job_id, session_id=session_id),
        upload_count=upload_count,
        document_types=document_types,
        manual_correction_fields=manual_correction_fields,
        time_to_first_draft_seconds=time_to_first_draft_seconds,
        missing_fields=missing_fields,
        abandoned_step=abandoned_step,
        packet_status=packet_status,
        document_count=document_count,
        issue_count=issue_count,
        blocking_issue_count=blocking_issue_count,
        review_issue_count=review_issue_count,
        normalized_line_count=normalized_line_count,
        line_group_count=line_group_count,
        manual_correction_count=manual_correction_count,
        override_count=override_count,
        export_action=export_action,
        time_to_summary_seconds=time_to_summary_seconds,
        time_to_export_seconds=time_to_export_seconds,
        taric_override_fields=taric_override_fields,
        metadata=safe_metadata,
    )


def build_broker_packet_uploaded_event(
    *,
    document_count: int,
    job_id: str | None = None,
    session_id: str | None = None,
    document_types: tuple[str, ...] = (),
    metadata: dict[str, object] | None = None,
) -> BrokerWorkflowEvent:
    """Build a packet-uploaded pilot analytics event.

    Args:
        document_count: Number of documents in the uploaded packet.
        job_id: Optional batch job identifier.
        session_id: Optional session identifier.
        document_types: Document type labels only, never filenames.
        metadata: Optional scalar metadata redacted before use.

    Returns:
        PII-safe packet upload analytics event.
    """

    return build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.PACKET_UPLOADED,
        job_id=job_id,
        session_id=session_id,
        upload_count=document_count,
        document_count=document_count,
        document_types=document_types,
        packet_status=BrokerPacketStatus.NOT_CHECKED,
        metadata=metadata,
    )


def build_broker_packet_summary_ready_event(
    *,
    packet_status: BrokerPacketStatus | str,
    document_count: int,
    issue_count: int,
    blocking_issue_count: int,
    review_issue_count: int,
    normalized_line_count: int,
    line_group_count: int,
    time_to_summary_seconds: float,
    job_id: str | None = None,
    session_id: str | None = None,
    metadata: dict[str, object] | None = None,
) -> BrokerWorkflowEvent:
    """Build a packet summary readiness pilot analytics event.

    Args:
        packet_status: Packet review status.
        document_count: Number of documents in the packet.
        issue_count: Total validation issue count.
        blocking_issue_count: Count of blocking issues.
        review_issue_count: Count of review-required issues.
        normalized_line_count: Count of normalized declaration lines.
        line_group_count: Count of tariff candidate line groups.
        time_to_summary_seconds: Seconds from upload to summary readiness.
        job_id: Optional batch job identifier.
        session_id: Optional session identifier.
        metadata: Optional scalar metadata redacted before use.

    Returns:
        PII-safe packet summary analytics event.
    """

    return build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.PACKET_SUMMARY_READY,
        job_id=job_id,
        session_id=session_id,
        packet_status=packet_status,
        document_count=document_count,
        issue_count=issue_count,
        blocking_issue_count=blocking_issue_count,
        review_issue_count=review_issue_count,
        normalized_line_count=normalized_line_count,
        line_group_count=line_group_count,
        time_to_summary_seconds=time_to_summary_seconds,
        metadata=metadata,
    )


def build_broker_review_correction_applied_event(
    *,
    manual_correction_fields: tuple[str, ...],
    job_id: str | None = None,
    session_id: str | None = None,
    packet_status: BrokerPacketStatus | str | None = None,
    manual_correction_count: int | None = None,
    metadata: dict[str, object] | None = None,
) -> BrokerWorkflowEvent:
    """Build a review-correction pilot analytics event.

    Args:
        manual_correction_fields: Corrected field keys only, never raw values.
        job_id: Optional batch job identifier.
        session_id: Optional session identifier.
        packet_status: Optional packet review status after the correction.
        manual_correction_count: Optional explicit correction count.
        metadata: Optional scalar metadata redacted before use.

    Returns:
        PII-safe review correction analytics event.
    """

    field_keys = _normalize_field_key_values(manual_correction_fields)
    return build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.REVIEW_CORRECTION_APPLIED,
        job_id=job_id,
        session_id=session_id,
        packet_status=packet_status,
        manual_correction_fields=field_keys,
        manual_correction_count=(
            len(manual_correction_fields)
            if manual_correction_count is None
            else manual_correction_count
        ),
        metadata=metadata,
    )


def build_broker_taric_override_applied_event(
    *,
    taric_override_fields: tuple[str, ...],
    job_id: str | None = None,
    session_id: str | None = None,
    packet_status: BrokerPacketStatus | str | None = None,
    normalized_line_count: int | None = None,
    line_group_count: int | None = None,
    override_count: int | None = None,
    metadata: dict[str, object] | None = None,
) -> BrokerWorkflowEvent:
    """Build a PII-safe TARIC override analytics event.

    Args:
        taric_override_fields: TARIC-related field keys only, never raw values.
        job_id: Optional batch job identifier.
        session_id: Optional session identifier.
        packet_status: Optional packet review status after override.
        normalized_line_count: Count of normalized declaration lines.
        line_group_count: Count of tariff candidate line groups.
        override_count: Optional explicit override count.
        metadata: Optional scalar metadata redacted before use.

    Returns:
        PII-safe TARIC override analytics event.
    """

    field_keys = _normalize_field_key_values(taric_override_fields)
    return build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.TARIC_OVERRIDE_APPLIED,
        job_id=job_id,
        session_id=session_id,
        packet_status=packet_status,
        normalized_line_count=normalized_line_count,
        line_group_count=line_group_count,
        override_count=len(taric_override_fields) if override_count is None else override_count,
        taric_override_fields=field_keys,
        metadata=metadata,
    )


def build_broker_review_workbook_exported_event(
    *,
    packet_status: BrokerPacketStatus | str,
    document_count: int,
    issue_count: int,
    blocking_issue_count: int,
    review_issue_count: int,
    normalized_line_count: int,
    line_group_count: int,
    time_to_export_seconds: float,
    job_id: str | None = None,
    session_id: str | None = None,
    manual_correction_count: int | None = None,
    override_count: int | None = None,
    export_action: str = "review_workbook_exported",
    metadata: dict[str, object] | None = None,
) -> BrokerWorkflowEvent:
    """Build a review workbook export pilot analytics event.

    Args:
        packet_status: Packet review status at export time.
        document_count: Number of documents in the packet.
        issue_count: Total validation issue count.
        blocking_issue_count: Count of blocking issues.
        review_issue_count: Count of review-required issues.
        normalized_line_count: Count of normalized declaration lines.
        line_group_count: Count of tariff candidate line groups.
        time_to_export_seconds: Seconds from upload to workbook export.
        job_id: Optional batch job identifier.
        session_id: Optional session identifier.
        manual_correction_count: Count of reviewer corrections before export.
        override_count: Count of reviewer overrides before export.
        export_action: PII-safe export action label.
        metadata: Optional scalar metadata redacted before use.

    Returns:
        PII-safe review workbook export analytics event.
    """

    return build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.REVIEW_WORKBOOK_EXPORTED,
        job_id=job_id,
        session_id=session_id,
        packet_status=packet_status,
        document_count=document_count,
        issue_count=issue_count,
        blocking_issue_count=blocking_issue_count,
        review_issue_count=review_issue_count,
        normalized_line_count=normalized_line_count,
        line_group_count=line_group_count,
        manual_correction_count=manual_correction_count,
        override_count=override_count,
        export_action=export_action,
        time_to_export_seconds=time_to_export_seconds,
        metadata=metadata,
    )


def build_batch_review_feedback_event(
    *,
    job_id: str,
    correction_note: str,
    would_save_time: Literal["yes", "no", "unsure"] | BrokerSaveTimeAnswer,
    extraction_quality: (
        Literal["excellent", "good", "partial", "poor", "not_used"]
        | BrokerWorkbenchExtractionQuality
        | None
    ) = None,
    missing_document_checks_useful: (
        Literal["useful", "partially_useful", "not_useful", "unsure", "not_used"]
        | BrokerFeedbackUsefulness
        | None
    ) = None,
    tariff_grouping_useful: (
        Literal["useful", "partially_useful", "not_useful", "unsure", "not_used"]
        | BrokerFeedbackUsefulness
        | None
    ) = None,
    excel_export_useful: (
        Literal["useful", "partially_useful", "not_useful", "unsure", "not_used"]
        | BrokerFeedbackUsefulness
        | None
    ) = None,
    would_process_another_packet: (
        Literal["yes", "no", "unsure"] | BrokerSaveTimeAnswer | None
    ) = None,
    correction_topics: tuple[str, ...] = (),
    session_id: str | None = None,
) -> BrokerWorkflowEvent:
    """Build a redacted event from the batch review feedback prompt.

    Args:
        job_id: Batch job identifier.
        correction_note: Free-text correction note to redact.
        would_save_time: Structured time-savings answer.
        extraction_quality: Structured packet extraction quality feedback.
        missing_document_checks_useful: Whether missing-document checks were useful.
        tariff_grouping_useful: Whether tariff grouping was useful.
        excel_export_useful: Whether Excel export was useful.
        would_process_another_packet: Whether user would process another packet.
        correction_topics: Structured correction topics.
        session_id: Optional session identifier.

    Returns:
        Redacted feedback analytics event.
    """

    answer = (
        would_save_time
        if isinstance(would_save_time, BrokerSaveTimeAnswer)
        else BrokerSaveTimeAnswer(would_save_time)
    )
    feedback = BrokerReviewFeedback(
        extraction_quality=extraction_quality,
        missing_document_checks_useful=missing_document_checks_useful,
        tariff_grouping_useful=tariff_grouping_useful,
        excel_export_useful=excel_export_useful,
        would_process_another_packet=would_process_another_packet,
        correction_topics=correction_topics,
        correction_note=correction_note,
        would_save_time=answer,
    )
    return feedback.to_event(job_id=job_id, session_id=session_id)


def emit_broker_workflow_event(event: BrokerWorkflowEvent) -> None:
    """Emit one broker workflow event through the redacted observability logger.

    Args:
        event: Event to emit.

    Returns:
        None.
    """

    metadata = json.loads(event.model_dump_json())
    metadata.pop("context", None)
    nested_metadata = metadata.pop("metadata", {})
    metadata.update(_broker_scalar_metadata(event))
    if isinstance(nested_metadata, Mapping):
        metadata.update(nested_metadata)
    emit_event(
        event.event_name.value,
        context=event.context,
        severity=TelemetrySeverity.INFO,
        status=TelemetryStatus.SUCCESS,
        metadata=metadata,
    )


def _broker_scalar_metadata(event: BrokerWorkflowEvent) -> dict[str, TelemetryValue]:
    metadata: dict[str, TelemetryValue] = {}
    document_type_counts = _document_type_count_summary(event.document_types)
    if document_type_counts:
        metadata["document_type_counts"] = document_type_counts
    return metadata
