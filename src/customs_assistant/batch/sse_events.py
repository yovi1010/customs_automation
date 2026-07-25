"""Typed server-sent event contracts for progressive BATCH review."""

from collections.abc import Mapping
from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel, Field, JsonValue, TypeAdapter

from customs_assistant.batch.models import JobStatus

_JSON_OBJECT_ADAPTER = TypeAdapter(dict[str, JsonValue])
_PYTHON_OBJECT_ADAPTER = TypeAdapter(dict[str, object])


def json_safe_model_payload(model: BaseModel) -> dict[str, JsonValue]:
    """Return a recursively JSON-safe representation of a Pydantic model.

    Args:
        model: Source model containing values such as Decimal, dates, enums, or
            nested Pydantic models.

    Returns:
        A validated JSON object suitable for an SSE data field.
    """

    return _JSON_OBJECT_ADAPTER.validate_python(model.model_dump(mode="json"))


def json_safe_mapping_payload(
    payload: Mapping[str, object],
) -> dict[str, JsonValue]:
    """Return a recursively JSON-safe representation of a mapping.

    Args:
        payload: Mapping containing display values such as decimals, dates, or
            enums that must cross the SSE boundary.

    Returns:
        A validated JSON object suitable for an SSE data field.
    """

    serialized = _PYTHON_OBJECT_ADAPTER.dump_python(dict(payload), mode="json")
    return _JSON_OBJECT_ADAPTER.validate_python(serialized)


def resolve_batch_sse_cursor(query_cursor: int, last_event_id: str | None) -> int:
    """Resolve a safe item cursor from the query and SSE resume header.

    Args:
        query_cursor: Explicit cursor supplied by the browser reconnect logic.
        last_event_id: Standard ``Last-Event-ID`` request header, when present.

    Returns:
        The greatest valid non-negative cursor supplied by either source.
    """

    header_cursor = 0
    if last_event_id:
        try:
            header_cursor = int(last_event_id)
        except ValueError:
            header_cursor = 0
    return max(0, query_cursor, header_cursor)


class BatchSseEvent(BaseModel):
    """Base contract for a typed BATCH server-sent event."""

    event_name: ClassVar[str]


class BatchProgressSseEvent(BatchSseEvent):
    """Progress update for a running BATCH job."""

    event_name: ClassVar[str] = "progress"
    processed: int = Field(ge=0)
    total: int = Field(ge=0)
    percent: int = Field(ge=0, le=100)
    status: JobStatus
    eta_seconds: int | None = Field(default=None, ge=0)


class BatchItemSseEvent(BatchSseEvent):
    """One newly available review line and its monotonic resume cursor."""

    event_name: ClassVar[str] = "item"
    cursor: int = Field(ge=1)
    index: int = Field(ge=0)
    item: dict[str, JsonValue]
    row: dict[str, JsonValue] = Field(default_factory=dict)
    html: str


class BatchCompleteSseEvent(BatchSseEvent):
    """Terminal BATCH job state."""

    event_name: ClassVar[str] = "complete"
    status: JobStatus
    total: int = Field(ge=0)
    processed: int = Field(ge=0)


class BatchErrorSseEvent(BatchSseEvent):
    """Reviewable stream failure safe to expose to a browser user."""

    event_name: ClassVar[str] = "error"
    message: str


class OcrExecutionStatus(StrEnum):
    """Reviewable execution state for one packet OCR file."""

    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class OcrFileExecutionState(BaseModel):
    """PII-safe OCR execution state exposed to the packet progress channel."""

    file_id: int = Field(ge=1)
    status: OcrExecutionStatus = OcrExecutionStatus.QUEUED
    attempts: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=2, ge=1)
    error_category: str = ""
    cache_hit: bool = False


class OcrProgressSseEvent(BatchSseEvent):
    """Whole-packet OCR state emitted through one progress connection."""

    event_name: ClassVar[str] = "ocr_progress"
    files: list[OcrFileExecutionState] = Field(default_factory=list)
    completed: int = Field(ge=0)
    total: int = Field(ge=0)
    percent: int = Field(ge=0, le=100)
    terminal: bool = False
    has_failures: bool = False


def encode_batch_sse_event(
    event: BatchSseEvent,
    *,
    event_id: int | None = None,
) -> str:
    """Encode one typed event using the SSE wire format.

    Args:
        event: Typed event contract to serialize in JSON mode.
        event_id: Optional monotonic item cursor for reconnect resumption.

    Returns:
        One complete SSE event block.
    """

    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.extend(
        [
            f"event: {event.event_name}",
            f"data: {event.model_dump_json()}",
        ]
    )
    return "\n".join(lines) + "\n\n"
