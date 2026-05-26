"""Broker workflow discovery analytics with PII-safe payloads."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from customs_assistant.observability.logger import emit_event
from customs_assistant.observability.models import (
    TelemetryContext,
    TelemetrySeverity,
    TelemetryStatus,
    TelemetryValue,
)
from customs_assistant.observability.redaction import redact_mapping, redact_text

BROKER_WORKFLOW_EVENT_SCHEMA_VERSION = "CA-P3-041.broker_workflow_event.v1"


class BrokerWorkflowEventName(StrEnum):
    """Analytics event names for broker workflow discovery."""

    UPLOAD_COMPLETED = "broker.upload_completed"
    DOCUMENT_TYPES_DETECTED = "broker.document_types_detected"
    MANUAL_CORRECTION = "broker.manual_correction"
    FIRST_DRAFT_READY = "broker.first_draft_ready"
    MISSING_FIELD_OBSERVED = "broker.missing_field_observed"
    STEP_ABANDONED = "broker.step_abandoned"
    BATCH_REVIEW_FEEDBACK = "broker.batch_review_feedback"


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
        feedback_correction_topics: Structured correction topics from feedback.
        would_save_time: Structured answer from broker feedback.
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
    feedback_correction_topics: tuple[str, ...] = Field(default_factory=tuple)
    feedback_note_redacted: str | None = None
    would_save_time: BrokerSaveTimeAnswer | None = None
    metadata: dict[str, TelemetryValue] = Field(default_factory=dict)

    @field_validator(
        "document_types",
        "manual_correction_fields",
        "missing_fields",
        "feedback_correction_topics",
    )
    @classmethod
    def _normalize_labels(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for value in values:
            text = value.strip().lower().replace(" ", "_")
            if text and text not in normalized:
                normalized.append(text)
        return tuple(normalized)


class BrokerReviewFeedback(BaseModel):
    """Structured feedback prompt shown after batch review.

    Args:
        correction_topics: Structured topics the broker corrected.
        correction_note: Optional free-text note, redacted before persistence.
        would_save_time: Whether the user believes the workflow saves time.
    """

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
            feedback_correction_topics=self.correction_topics,
            feedback_note_redacted=redact_text(self.correction_note) if self.correction_note else None,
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
        metadata: Optional scalar metadata redacted before use.

    Returns:
        Broker workflow event.
    """

    return BrokerWorkflowEvent(
        event_name=event_name,
        context=TelemetryContext(job_id=job_id, session_id=session_id),
        upload_count=upload_count,
        document_types=document_types,
        manual_correction_fields=manual_correction_fields,
        time_to_first_draft_seconds=time_to_first_draft_seconds,
        missing_fields=missing_fields,
        abandoned_step=abandoned_step,
        metadata=redact_mapping(metadata or {}),
    )


def build_batch_review_feedback_event(
    *,
    job_id: str,
    correction_note: str,
    would_save_time: Literal["yes", "no", "unsure"] | BrokerSaveTimeAnswer,
    correction_topics: tuple[str, ...] = (),
    session_id: str | None = None,
) -> BrokerWorkflowEvent:
    """Build a redacted event from the batch review feedback prompt.

    Args:
        job_id: Batch job identifier.
        correction_note: Free-text correction note to redact.
        would_save_time: Structured time-savings answer.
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
    emit_event(
        event.event_name.value,
        context=event.context,
        severity=TelemetrySeverity.INFO,
        status=TelemetryStatus.SUCCESS,
        metadata=metadata,
    )
