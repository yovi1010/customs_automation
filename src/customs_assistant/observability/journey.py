"""Durable, content-free beta diagnostics, request context, and operator export.

Run ``python -m customs_assistant.observability.journey --sessions`` or
``--session ID`` / ``--job ID`` on the application host. IDs may be raw or hashed.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import inspect
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, ParamSpec, TypeVar

from customs_assistant.observability.models import TelemetryContext

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

P = ParamSpec("P")
R = TypeVar("R")

_context: ContextVar[TelemetryContext | None] = ContextVar("journey_context", default=None)
_outcome: ContextVar[dict[str, str] | None] = ContextVar("journey_outcome", default=None)
_maintenance: dict[str, float] = {}
_lock = threading.Lock()


def current_context() -> TelemetryContext:
    """Return inherited correlation without sharing mutable context between tasks."""
    value = _context.get()
    return value.model_copy(deep=True) if value else TelemetryContext()


@contextmanager
def journey_context(**identifiers: str | None) -> Iterator[TelemetryContext]:
    """Bind identifiers for a request or worker and restore them on every exit."""
    context = current_context().model_copy(update={k: v for k, v in identifiers.items() if v is not None})
    token = _context.set(context)
    try:
        yield context
    finally:
        _context.reset(token)


def mark_outcome(status: str) -> None:
    """Distinguish a handled workflow failure from successful HTTP delivery."""
    value = _outcome.get()
    if value is not None:
        value["status"] = status


def traced_job(stage: str) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Bind durable job/owner context even when a worker resumes after restart."""

    def decorate(function: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        signature = inspect.signature(function)

        @functools.wraps(function)
        async def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            from customs_assistant.core.config import get_config
            from customs_assistant.observability.logger import emit_event
            from customs_assistant.observability.models import TelemetryStatus

            if not get_config().journey_enabled:
                return await function(*args, **kwargs)

            bound = signature.bind(*args, **kwargs).arguments
            job = bound.get("job")
            processor = bound.get("self") or bound.get("processor")
            if job is None and processor is not None:
                job = processor.jobs.get(bound.get("job_id"))
            request = bound.get("request")
            row = bound.get("row")
            file_id = row.get("id") if isinstance(row, dict) else getattr(row, "id", None)
            with journey_context(
                job_id=getattr(job, "job_id", getattr(request, "job_id", bound.get("job_id"))),
                session_id=getattr(job, "owner_id", getattr(request, "session_id", bound.get("session_id"))),
                document_id=str(file_id) if file_id is not None else None,
            ):
                started = time.monotonic()
                emit_event("journey.worker.started", status=TelemetryStatus.STARTED, safe_details={"stage": stage})
                try:
                    return await function(*args, **kwargs)
                except BaseException as exc:
                    emit_event(
                        "journey.worker.failed",
                        status=TelemetryStatus.FAILURE,
                        safe_details={"stage": stage, **failure_metadata(exc)},
                    )
                    raise
                finally:
                    emit_event(
                        "journey.worker.finished",
                        duration_ms=(time.monotonic() - started) * 1000,
                        safe_details={"stage": stage},
                    )

        return wrapped

    return decorate


def identifier(value: str) -> str:
    """Match the existing telemetry sink's correlation digest."""
    return "ctx_" + hashlib.sha256(value.encode()).hexdigest()[:12]


def failure_metadata(exc: BaseException) -> dict[str, object]:
    """Record safe categories and code frames, never exception text or locals."""
    import asyncio

    import httpx

    status = getattr(exc, "status_code", None)
    reason = "unexpected_error"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        reason = "timeout"
    elif isinstance(exc, asyncio.CancelledError):
        reason = "cancelled"
    elif status == 429:
        reason = "rate_limited"
    elif isinstance(exc, (ConnectionError, httpx.ConnectError)):
        reason = "connection_error"
    elif isinstance(exc, ValueError):
        # Only exact developer-owned reason codes may survive redaction.
        reason = (
            str(exc)
            if str(exc)
            in {
                "revision_changed",
                "review_pending",
                "packet_evidence_missing",
                "invalid_candidate_action",
                "unknown_candidate",
                "preview_line_set_changed",
            }
            else "invalid_input"
        )
    frames: list[str] = []
    tb = exc.__traceback__
    while tb:
        code = tb.tb_frame.f_code
        frames.append(f"{Path(code.co_filename).name}:{code.co_name}:{tb.tb_lineno}")
        tb = tb.tb_next
    return {
        "reason_code": reason,
        "error_class": type(exc).__name__,
        "stack_frames": " | ".join(frames[-8:]),
        "http_status": status if isinstance(status, int) else None,
    }


def _connect(path: str) -> sqlite3.Connection:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(target, timeout=1)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("""CREATE TABLE IF NOT EXISTS journey_events (
        event_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, session_id TEXT,
        job_id TEXT, payload TEXT NOT NULL)""")
    connection.execute("CREATE INDEX IF NOT EXISTS journey_session ON journey_events(session_id,timestamp)")
    connection.execute("CREATE INDEX IF NOT EXISTS journey_job ON journey_events(job_id,timestamp)")
    connection.execute("CREATE INDEX IF NOT EXISTS journey_time ON journey_events(timestamp)")
    return connection


def persist_event(payload: dict[str, object]) -> None:
    """Store the already sanitized telemetry payload; diagnostics cannot fail work."""
    from customs_assistant.core.config import get_config

    config = get_config()
    if not config.journey_enabled:
        return
    try:
        with _lock, closing(_connect(config.journey_db_path)) as connection, connection:
            context = payload.get("context", {})
            connection.execute(
                "INSERT OR IGNORE INTO journey_events VALUES(?,?,?,?,?)",
                (
                    payload["event_id"],
                    payload["timestamp"],
                    context.get("session_id"),
                    context.get("job_id"),
                    json.dumps(payload, ensure_ascii=True),
                ),
            )
            now = time.monotonic()
            if now - _maintenance.get(config.journey_db_path, -3600) >= 60:
                cutoff = (datetime.now(UTC) - timedelta(days=config.journey_retention_days)).isoformat()
                connection.execute("DELETE FROM journey_events WHERE timestamp < ?", (cutoff,))
                _maintenance[config.journey_db_path] = now
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).error("journey.storage_unavailable")


def read_timeline(path: str, *, session_id: str | None = None, job_id: str | None = None) -> list[dict]:
    """Read a session/job timeline without exposing a public diagnostics endpoint."""
    clauses, params = [], []
    for column, value in (("session_id", session_id), ("job_id", job_id)):
        if value:
            clauses.append(f"{column} = ?")
            params.append(value if value.startswith("ctx_") else identifier(value))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with closing(sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True)) as connection:
        rows = connection.execute("SELECT payload FROM journey_events" + where + " ORDER BY timestamp,rowid", params)
        return [json.loads(row[0]) for row in rows]


def document_inventory(path: str, session_id: str) -> list[dict]:
    """Return retained document metadata to the local operator, never normal logs."""
    expected = session_id if session_id.startswith("ctx_") else identifier(session_id)
    with closing(sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT id,session_id,filename,mime_type,size_bytes,created_at,last_accessed_at "
            "FROM batch_files ORDER BY created_at,id"
        )
        return [
            {key: row[key] for key in row if key != "session_id"}
            for row in rows
            if identifier(str(row["session_id"])) == expected
        ]


def main() -> None:
    """Print an operator-readable session inventory or complete JSON timeline."""
    from customs_assistant.core.config import get_config

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=get_config().journey_db_path)
    parser.add_argument("--session")
    parser.add_argument("--job")
    parser.add_argument("--sessions", action="store_true")
    parser.add_argument(
        "--documents", action="store_true", help="Private retained-document inventory; requires --session"
    )
    args = parser.parse_args()
    if args.documents:
        if not args.session:
            parser.error("--documents requires --session")
        print(json.dumps(document_inventory(get_config().batch_file_repository_path, args.session), indent=2))
        return
    events = read_timeline(args.db, session_id=args.session, job_id=args.job)
    if args.sessions:
        sessions = {}
        for event in events:
            key = event["context"].get("session_id")
            if not key:
                continue
            item = sessions.setdefault(
                key, {"session_id": key, "first_event": event["timestamp"], "events": 0, "failures": 0}
            )
            item["last_event"] = event["timestamp"]
            item["events"] += 1
            item["failures"] += event.get("status") in {"failure", "blocked"}
        events = list(sessions.values())
    print(json.dumps(events, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
