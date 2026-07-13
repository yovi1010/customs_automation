"""Durable, resumable batch orchestration backed by SQLite."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from collections.abc import Iterator, MutableMapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

from customs_assistant.batch.document_intelligence.review_commands import ReviewRevisionConflict
from customs_assistant.batch.models import BatchJob, JobStatus, ProcessedLineItem


class StageState(StrEnum):
    """Lifecycle of a resumable stage."""

    QUEUED = "queued"
    RUNNING = "running"
    RETRYABLE_FAILURE = "retryable_failure"
    REVIEW_WAIT = "review_wait"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    STALE = "stale"
    CANCELLED = "cancelled"


class StageAttempt(BaseModel):
    """Persisted stage-attempt contract."""

    job_id: str
    stage: str
    input_key: str
    input_digest: str
    stage_version: str
    state: StageState = StageState.QUEUED
    attempt_count: int = 0
    max_attempts: int = 3
    worker_id: str | None = None
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    artifact_digest: str | None = None
    next_attempt_at: datetime | None = None
    diagnostic: str | None = None


class LeaseLostError(RuntimeError):
    """A worker no longer owns a stage lease."""


def _same_processed_source(persisted: ProcessedLineItem, incoming: ProcessedLineItem) -> bool:
    """Compare content-bound identities, failing closed for legacy ordinal IDs."""

    fingerprints = (
        persisted.source_identity_sha256,
        incoming.source_identity_sha256,
    )
    if any(fingerprints):
        return fingerprints[0] is not None and fingerprints[0] == fingerprints[1]

    def anchors(item: ProcessedLineItem) -> tuple[tuple[object, ...], ...]:
        return tuple(
            sorted(
                (
                    (
                        evidence.source_document,
                        evidence.page_number,
                        evidence.table_id,
                        evidence.row_number,
                        evidence.line_number,
                    )
                    for evidence in item.source_provenance
                ),
                key=repr,
            )
        )

    persisted_anchors = anchors(persisted)
    incoming_anchors = anchors(incoming)
    if persisted_anchors or incoming_anchors:
        return persisted_anchors == incoming_anchors
    return persisted.description == incoming.description


class BatchJobRepository(MutableMapping[str, BatchJob]):
    """Authoritative job store; legacy memory jobs require explicit import at cutover."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def _init(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as c:
            c.executescript("""
        CREATE TABLE IF NOT EXISTS batch_jobs(job_id TEXT PRIMARY KEY,payload TEXT NOT NULL,updated_at TEXT NOT NULL,owner_id TEXT NOT NULL DEFAULT 'legacy',tenant_id TEXT NOT NULL DEFAULT 'default');
        CREATE TABLE IF NOT EXISTS artifacts(digest TEXT PRIMARY KEY,payload BLOB NOT NULL,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS artifact_scopes(digest TEXT NOT NULL,job_id TEXT NOT NULL,PRIMARY KEY(digest,job_id),FOREIGN KEY(digest) REFERENCES artifacts(digest),FOREIGN KEY(job_id) REFERENCES batch_jobs(job_id));
        CREATE TABLE IF NOT EXISTS stages(job_id TEXT NOT NULL,stage TEXT NOT NULL,input_key TEXT NOT NULL,state TEXT NOT NULL,attempt_count INTEGER NOT NULL DEFAULT 0,max_attempts INTEGER NOT NULL DEFAULT 3,worker_id TEXT,lease_token TEXT,lease_expires_at TEXT,artifact_digest TEXT,next_attempt_at TEXT,diagnostic TEXT,updated_at TEXT NOT NULL,PRIMARY KEY(job_id,stage,input_key),FOREIGN KEY(job_id) REFERENCES batch_jobs(job_id));
        CREATE TABLE IF NOT EXISTS export_audit(audit_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,payload TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS deletion_audit(job_id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,tenant_id TEXT NOT NULL,deleted_at TEXT NOT NULL,reason TEXT NOT NULL);
        """)
            columns = {row["name"] for row in c.execute("PRAGMA table_info(stages)")}
            if "input_digest" not in columns:
                c.execute("ALTER TABLE stages ADD COLUMN input_digest TEXT")
                c.execute("UPDATE stages SET input_digest=input_key WHERE input_digest IS NULL")
            if "stage_version" not in columns:
                c.execute("ALTER TABLE stages ADD COLUMN stage_version TEXT NOT NULL DEFAULT 'v1'")
            job_columns = {row["name"] for row in c.execute("PRAGMA table_info(batch_jobs)")}
            if "owner_id" not in job_columns:
                c.execute("ALTER TABLE batch_jobs ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'legacy'")
            if "tenant_id" not in job_columns:
                c.execute("ALTER TABLE batch_jobs ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default'")
            c.execute(
                "INSERT OR IGNORE INTO artifact_scopes(digest,job_id) "
                "SELECT input_digest,job_id FROM stages WHERE input_digest IS NOT NULL "
                "UNION SELECT artifact_digest,job_id FROM stages WHERE artifact_digest IS NOT NULL"
            )

    def __getitem__(self, key: str) -> BatchJob:
        with self._connect() as c:
            r = c.execute("SELECT payload FROM batch_jobs WHERE job_id=?", (key,)).fetchone()
        if r is None:
            raise KeyError(key)
        return BatchJob.model_validate_json(r[0])

    def __setitem__(self, key: str, value: BatchJob) -> None:
        if key != value.job_id:
            raise ValueError("key must match job_id")
        with self._connect() as c:
            c.execute(
                "INSERT INTO batch_jobs(job_id,payload,updated_at,owner_id,tenant_id) VALUES(?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at,owner_id=excluded.owner_id,tenant_id=excluded.tenant_id",
                (key, value.model_dump_json(exclude_none=False), _iso(_now()), value.owner_id, value.tenant_id),
            )

    def get_scoped(self, job_id: str, *, owner_id: str, tenant_id: str) -> BatchJob | None:
        """Return a job only when its persisted ownership scope matches."""
        with self._connect() as c:
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job_id, owner_id, tenant_id),
            ).fetchone()
        return BatchJob.model_validate_json(row[0]) if row is not None else None

    def touch_scoped(
        self,
        job_id: str,
        *,
        owner_id: str,
        tenant_id: str,
        accessed_at: datetime,
    ) -> BatchJob | None:
        """Atomically update access time without overwriting newer progress."""

        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job_id, owner_id, tenant_id),
            ).fetchone()
            if row is None:
                return None
            job = BatchJob.model_validate_json(row["payload"])
            job.last_accessed = accessed_at
            c.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=? "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (
                    job.model_dump_json(exclude_none=False),
                    _iso(_now()),
                    job_id,
                    owner_id,
                    tenant_id,
                ),
            )
            return job

    def clear_owner(self, *, owner_id: str, tenant_id: str) -> int:
        """Delete one owner's unprotected jobs and leave other scopes untouched."""
        with self._connect() as c:
            rows = c.execute(
                "SELECT job_id FROM batch_jobs WHERE owner_id=? AND tenant_id=?",
                (owner_id, tenant_id),
            ).fetchall()
        removed = 0
        for row in rows:
            try:
                del self[row[0]]
            except ValueError:
                continue
            removed += 1
        return removed

    def __delitem__(self, key: str) -> None:
        with self._connect() as c:
            row = c.execute("SELECT payload FROM batch_jobs WHERE job_id=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            job = BatchJob.model_validate_json(row["payload"])
            ledger = job.packet_snapshot_ledger
            if (
                c.execute("SELECT 1 FROM export_audit WHERE job_id=? AND approved=1", (key,)).fetchone()
                or (ledger is not None and ledger.active_approval is not None)
                or job.legal_hold
            ):
                raise ValueError("approved audit is retention-protected")
            c.execute("DELETE FROM stages WHERE job_id=?", (key,))
            c.execute("DELETE FROM artifact_scopes WHERE job_id=?", (key,))
            c.execute(
                "DELETE FROM artifacts WHERE NOT EXISTS (SELECT 1 FROM artifact_scopes WHERE artifact_scopes.digest=artifacts.digest)"
            )
            c.execute("DELETE FROM batch_jobs WHERE job_id=?", (key,))
            c.execute(
                "INSERT OR IGNORE INTO deletion_audit VALUES(?,?,?,?,?)",
                (key, job.owner_id, job.tenant_id, _iso(_now()), "retention_or_owner_request"),
            )

    def __iter__(self) -> Iterator[str]:
        with self._connect() as c:
            rows = c.execute("SELECT job_id FROM batch_jobs ORDER BY job_id").fetchall()
        return iter(r[0] for r in rows)

    def __len__(self) -> int:
        with self._connect() as c:
            return int(c.execute("SELECT count(*) FROM batch_jobs").fetchone()[0])

    def save(self, job: BatchJob) -> None:
        self[job.job_id] = job

    def save_progress(self, job: BatchJob) -> bool:
        """Atomically persist a monotonic in-flight job checkpoint."""

        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job.job_id, job.owner_id, job.tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("batch job is not accessible")
            persisted = BatchJob.model_validate_json(row["payload"])
            if (
                persisted.status is not JobStatus.PROCESSING
                and job.status is JobStatus.PROCESSING
            ):
                return False
            if (
                job.processed_items < persisted.processed_items
                or job.total_items < persisted.total_items
            ):
                return False
            worker_access = job.last_accessed
            persisted_access = persisted.last_accessed
            if worker_access.tzinfo is None:
                worker_access = worker_access.replace(tzinfo=UTC)
            if persisted_access.tzinfo is None:
                persisted_access = persisted_access.replace(tzinfo=UTC)
            if persisted_access > worker_access:
                job.last_accessed = persisted.last_accessed
            c.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=? "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (
                    job.model_dump_json(exclude_none=False),
                    _iso(_now()),
                    job.job_id,
                    job.owner_id,
                    job.tenant_id,
                ),
            )
            return True

    def reset_extraction_progress(
        self,
        job: BatchJob,
        *,
        stage_attempt: StageAttempt | None = None,
    ) -> bool:
        """Atomically persist a clean extraction-attempt boundary."""

        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job.job_id, job.owner_id, job.tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("batch job is not accessible")
            persisted = BatchJob.model_validate_json(row["payload"])
            if persisted.status not in {JobStatus.PROCESSING, JobStatus.ERROR}:
                return False
            if stage_attempt is not None:
                owns_live_lease = (
                    stage_attempt.job_id == job.job_id
                    and stage_attempt.stage == "packet_pipeline"
                    and stage_attempt.lease_token is not None
                    and c.execute(
                        "SELECT 1 FROM stages WHERE job_id=? AND stage=? AND input_key=? "
                        "AND state=? AND lease_token=? AND lease_expires_at>?",
                        (
                            stage_attempt.job_id,
                            stage_attempt.stage,
                            stage_attempt.input_key,
                            StageState.RUNNING,
                            stage_attempt.lease_token,
                            _iso(_now()),
                        ),
                    ).fetchone()
                    is not None
                )
                if not owns_live_lease:
                    return False
            elif persisted.status is JobStatus.ERROR:
                return False
            persisted.status = JobStatus.PROCESSING
            persisted.error = None
            job.status = JobStatus.PROCESSING
            job.error = None
            persisted.items = []
            persisted.processed_items = 0
            persisted.total_items = job.total_items
            persisted.processing_start_time = job.processing_start_time
            c.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=? "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (
                    persisted.model_dump_json(exclude_none=False),
                    _iso(_now()),
                    job.job_id,
                    job.owner_id,
                    job.tenant_id,
                ),
            )
            return True

    def save_reviewed(self, job: BatchJob, *, expected_revision: int) -> None:
        """Atomically save a scoped review update based on an exact revision."""

        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job.job_id, job.owner_id, job.tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("batch job is not accessible")
            persisted = BatchJob.model_validate_json(row["payload"])
            current_revision = (
                persisted.packet_review_command_log.revision
                if persisted.packet_review_command_log is not None
                else 0
            )
            if current_revision != expected_revision:
                raise ReviewRevisionConflict(expected_revision, current_revision)
            c.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=?,owner_id=?,tenant_id=? "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (
                    job.model_dump_json(exclude_none=False),
                    _iso(_now()),
                    job.owner_id,
                    job.tenant_id,
                    job.job_id,
                    job.owner_id,
                    job.tenant_id,
                ),
            )

    def save_item(self, job: BatchJob, *, item_index: int) -> None:
        """Atomically replace one authorized item without overwriting job audit state."""

        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job.job_id, job.owner_id, job.tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("batch job is not accessible")
            persisted = BatchJob.model_validate_json(row["payload"])
            if (
                item_index < 0
                or item_index >= len(job.items)
                or item_index >= len(persisted.items)
            ):
                raise IndexError("batch item is not available")
            persisted_item = persisted.items[item_index]
            incoming_item = job.items[item_index]
            has_source_identity = bool(
                persisted_item.source_line_id or incoming_item.source_line_id
            )
            if (
                has_source_identity
                and persisted_item.source_line_id != incoming_item.source_line_id
            ):
                raise ValueError("batch item identity changed")
            if has_source_identity and not _same_processed_source(
                persisted_item, incoming_item
            ):
                raise ValueError("batch item identity changed")
            has_stable_identity = bool(persisted_item.line_id or incoming_item.line_id)
            if (
                not has_source_identity
                and has_stable_identity
                and persisted_item.line_id != incoming_item.line_id
            ):
                raise ValueError("batch item identity changed")
            if (
                not has_source_identity
                and not has_stable_identity
                and persisted_item.line_number != incoming_item.line_number
            ):
                raise ValueError("batch item identity changed")
            items = [item.model_copy(deep=True) for item in persisted.items]
            items[item_index] = incoming_item.model_copy(deep=True)
            persisted.items = items
            c.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=? "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (
                    persisted.model_dump_json(exclude_none=False),
                    _iso(_now()),
                    job.job_id,
                    job.owner_id,
                    job.tenant_id,
                ),
            )

    def clear_unprotected(self) -> int:
        removed = 0
        for job_id in list(self):
            try:
                del self[job_id]
            except ValueError:
                continue
            removed += 1
        return removed

    def cleanup_expired(self, cutoff: datetime) -> int:
        """Delete expired jobs while deterministically skipping retained approvals."""
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=UTC)
        removed = 0
        for job_id in list(self):
            job = self[job_id]
            last_accessed = job.last_accessed
            if last_accessed.tzinfo is None:
                last_accessed = last_accessed.replace(tzinfo=UTC)
            if last_accessed >= cutoff:
                continue
            try:
                del self[job_id]
            except ValueError:
                continue
            removed += 1
        return removed

    def record_audit(self, audit_id: str, job_id: str, payload: dict[str, object], *, approved: bool) -> None:
        with self._connect() as c:
            c.execute(
                "INSERT OR IGNORE INTO export_audit VALUES(?,?,?,?,?)",
                (audit_id, job_id, _canon(payload).decode(), int(approved), _iso(_now())),
            )


class DurableStageOrchestrator:
    """Lease, recover, retry, and atomically commit immutable stage outputs."""

    def __init__(self, repository: BatchJobRepository) -> None:
        self.repository = repository

    def enqueue(
        self,
        job_id: str,
        stage: str,
        input_payload: object,
        *,
        stage_version: str = "v1",
        max_attempts: int = 3,
    ) -> StageAttempt:
        input_digest = hashlib.sha256(_canon(input_payload)).hexdigest()
        key = hashlib.sha256(_canon({"input_digest": input_digest, "stage_version": stage_version})).hexdigest()
        with self.repository._connect() as c:
            c.execute(
                "INSERT OR IGNORE INTO artifacts VALUES(?,?,?)",
                (input_digest, _canon(input_payload), _iso(_now())),
            )
            c.execute(
                "INSERT OR IGNORE INTO artifact_scopes(digest,job_id) VALUES(?,?)",
                (input_digest, job_id),
            )
            c.execute(
                "INSERT OR IGNORE INTO stages(job_id,stage,input_key,state,max_attempts,updated_at,input_digest,stage_version) VALUES(?,?,?,?,?,?,?,?)",
                (job_id, stage, key, StageState.QUEUED, max_attempts, _iso(_now()), input_digest, stage_version),
            )
        return self.get(job_id, stage, key)

    def claim(
        self, job_id: str, stage: str, input_key: str, worker_id: str, *, lease_seconds: int = 60
    ) -> StageAttempt | None:
        now = _now()
        token = hashlib.sha256(f"{worker_id}:{now.isoformat()}".encode()).hexdigest()
        with self.repository._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute(
                "SELECT * FROM stages WHERE job_id=? AND stage=? AND input_key=?", (job_id, stage, input_key)
            ).fetchone()
            if r is None or r["state"] in (
                StageState.COMPLETED,
                StageState.BLOCKED,
                StageState.CANCELLED,
                StageState.REVIEW_WAIT,
            ):
                return None
            if (
                r["state"] == StageState.RUNNING
                and _parse(r["lease_expires_at"])
                and _parse(r["lease_expires_at"]) > now
            ):
                return None
            if _parse(r["next_attempt_at"]) and _parse(r["next_attempt_at"]) > now:
                return None
            n = r["attempt_count"] + 1
            if n > r["max_attempts"]:
                c.execute(
                    "UPDATE stages SET state=?,diagnostic=? WHERE job_id=? AND stage=? AND input_key=?",
                    (StageState.BLOCKED, "retry limit exhausted; operator review required", job_id, stage, input_key),
                )
                return None
            c.execute(
                "UPDATE stages SET state=?,attempt_count=?,worker_id=?,lease_token=?,lease_expires_at=?,updated_at=? WHERE job_id=? AND stage=? AND input_key=?",
                (
                    StageState.RUNNING,
                    n,
                    worker_id,
                    token,
                    _iso(now + timedelta(seconds=lease_seconds)),
                    _iso(now),
                    job_id,
                    stage,
                    input_key,
                ),
            )
        return self.get(job_id, stage, input_key)

    def heartbeat(self, a: StageAttempt, *, lease_seconds: int = 60) -> StageAttempt:
        self._update(a, "lease_expires_at=?", (_iso(_now() + timedelta(seconds=lease_seconds)),))
        return self.get(a.job_id, a.stage, a.input_key)

    def save_job_with_lease(self, a: StageAttempt, job: BatchJob) -> None:
        """Persist a final job payload only while the exact stage lease is live."""

        if job.job_id != a.job_id:
            raise ValueError("stage attempt does not belong to batch job")
        with self.repository._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._owner(c, a)
            updated = c.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=? "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (
                    job.model_dump_json(exclude_none=False),
                    _iso(_now()),
                    job.job_id,
                    job.owner_id,
                    job.tenant_id,
                ),
            )
            if not updated.rowcount:
                raise PermissionError("batch job is not accessible")

    def commit(self, a: StageAttempt, output: object, *, job: BatchJob | None = None) -> StageAttempt:
        payload = _canon(output)
        digest = hashlib.sha256(payload).hexdigest()
        now = _iso(_now())
        with self.repository._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._owner(c, a)
            c.execute("INSERT OR IGNORE INTO artifacts VALUES(?,?,?)", (digest, payload, now))
            c.execute(
                "INSERT OR IGNORE INTO artifact_scopes(digest,job_id) VALUES(?,?)",
                (digest, a.job_id),
            )
            if job:
                c.execute(
                    "INSERT INTO batch_jobs(job_id,payload,updated_at,owner_id,tenant_id) VALUES(?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at,owner_id=excluded.owner_id,tenant_id=excluded.tenant_id",
                    (job.job_id, job.model_dump_json(exclude_none=False), now, job.owner_id, job.tenant_id),
                )
            c.execute(
                "UPDATE stages SET state=?,artifact_digest=?,lease_token=NULL,lease_expires_at=NULL,updated_at=? WHERE job_id=? AND stage=? AND input_key=?",
                (StageState.COMPLETED, digest, now, a.job_id, a.stage, a.input_key),
            )
        return self.get(a.job_id, a.stage, a.input_key)

    def fail(self, a: StageAttempt, diagnostic: str, *, backoff_seconds: int = 0) -> StageAttempt:
        state = StageState.BLOCKED if a.attempt_count >= a.max_attempts else StageState.RETRYABLE_FAILURE
        self._update(
            a,
            "state=?,diagnostic=?,next_attempt_at=?,lease_token=NULL,lease_expires_at=NULL",
            (
                state,
                "stage execution failed; operator review required",
                _iso(_now() + timedelta(seconds=backoff_seconds)),
            ),
        )
        return self.get(a.job_id, a.stage, a.input_key)

    def wait_for_review(self, a: StageAttempt) -> StageAttempt:
        self._update(a, "state=?,lease_token=NULL,lease_expires_at=NULL", (StageState.REVIEW_WAIT,))
        return self.get(a.job_id, a.stage, a.input_key)

    def resume(self, job_id: str, stage: str, input_key: str) -> StageAttempt:
        with self.repository._connect() as c:
            c.execute(
                "UPDATE stages SET state=?,updated_at=? WHERE job_id=? AND stage=? AND input_key=? AND state=?",
                (StageState.QUEUED, _iso(_now()), job_id, stage, input_key, StageState.REVIEW_WAIT),
            )
        return self.get(job_id, stage, input_key)

    def cancel(self, job_id: str, stage: str, input_key: str) -> StageAttempt:
        """Cancel an unfinished stage and revoke any outstanding lease."""
        with self.repository._connect() as c:
            c.execute(
                "UPDATE stages SET state=?,lease_token=NULL,lease_expires_at=NULL,updated_at=? "
                "WHERE job_id=? AND stage=? AND input_key=? AND state<>?",
                (
                    StageState.CANCELLED,
                    _iso(_now()),
                    job_id,
                    stage,
                    input_key,
                    StageState.COMPLETED,
                ),
            )
        return self.get(job_id, stage, input_key)

    def mark_expired_stale(self) -> int:
        """Revoke timed-out running attempts so operators can inspect them."""
        with self.repository._connect() as c:
            result = c.execute(
                "UPDATE stages SET state=?,lease_token=NULL,lease_expires_at=NULL,updated_at=? "
                "WHERE state=? AND lease_expires_at<=?",
                (StageState.STALE, _iso(_now()), StageState.RUNNING, _iso(_now())),
            )
            return result.rowcount

    def recoverable(self) -> list[StageAttempt]:
        """Return queued, due-retry, and expired-running stages."""
        now = _iso(_now())
        with self.repository._connect() as c:
            rows = c.execute(
                "SELECT * FROM stages WHERE state=? OR "
                "(state=? AND (next_attempt_at IS NULL OR next_attempt_at<=?)) OR "
                "(state=? AND lease_expires_at<=?) ORDER BY job_id,stage,input_key",
                (StageState.QUEUED, StageState.RETRYABLE_FAILURE, now, StageState.RUNNING, now),
            ).fetchall()
        return [_attempt(row) for row in rows]

    def input_payload(self, attempt: StageAttempt) -> bytes:
        """Return persisted input bytes for restart reconstruction."""
        job = self.repository[attempt.job_id]
        with self.repository._connect() as c:
            stage_exists = c.execute(
                "SELECT 1 FROM stages WHERE job_id=? AND stage=? AND input_key=? AND input_digest=?",
                (attempt.job_id, attempt.stage, attempt.input_key, attempt.input_digest),
            ).fetchone()
        if stage_exists is None:
            raise KeyError((attempt.job_id, attempt.stage, attempt.input_key))
        return self.artifact(
            attempt.input_digest,
            job_id=attempt.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )

    def input_value(self, attempt: StageAttempt) -> object:
        """Decode a persisted canonical input for restart reconstruction."""

        return _decanon(self.input_payload(attempt))

    def artifact(
        self,
        digest: str,
        *,
        job_id: str,
        owner_id: str,
        tenant_id: str,
    ) -> bytes:
        """Return an artifact only through an owner-scoped job reference."""
        with self.repository._connect() as c:
            r = c.execute(
                "SELECT a.payload FROM artifacts a JOIN artifact_scopes s ON s.digest=a.digest "
                "JOIN batch_jobs j ON j.job_id=s.job_id "
                "WHERE a.digest=? AND j.job_id=? AND j.owner_id=? AND j.tenant_id=?",
                (digest, job_id, owner_id, tenant_id),
            ).fetchone()
        if r is None:
            raise KeyError(digest)
        return bytes(r[0])

    def get(self, job_id: str, stage: str, input_key: str) -> StageAttempt:
        with self.repository._connect() as c:
            r = c.execute(
                "SELECT * FROM stages WHERE job_id=? AND stage=? AND input_key=?", (job_id, stage, input_key)
            ).fetchone()
        if r is None:
            raise KeyError((job_id, stage, input_key))
        return _attempt(r)

    def _update(self, a: StageAttempt, sql: str, values: tuple[object, ...]) -> None:
        with self.repository._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._owner(c, a)
            if not c.execute(
                f"UPDATE stages SET {sql},updated_at=? WHERE job_id=? AND stage=? AND input_key=? AND lease_token=?",
                (*values, _iso(_now()), a.job_id, a.stage, a.input_key, a.lease_token),
            ).rowcount:
                raise LeaseLostError("lease lost")

    @staticmethod
    def _owner(c: sqlite3.Connection, a: StageAttempt) -> None:
        r = c.execute(
            "SELECT state,lease_token,lease_expires_at FROM stages WHERE job_id=? AND stage=? AND input_key=?",
            (a.job_id, a.stage, a.input_key),
        ).fetchone()
        if (
            r is None
            or r[0] != StageState.RUNNING
            or r[1] != a.lease_token
            or not _parse(r[2])
            or _parse(r[2]) <= _now()
        ):
            raise LeaseLostError("lease lost or expired")


def _attempt(r: sqlite3.Row) -> StageAttempt:
    return StageAttempt(
        job_id=r["job_id"],
        stage=r["stage"],
        input_key=r["input_key"],
        input_digest=r["input_digest"] or r["input_key"],
        stage_version=r["stage_version"],
        state=r["state"],
        attempt_count=r["attempt_count"],
        max_attempts=r["max_attempts"],
        worker_id=r["worker_id"],
        lease_token=r["lease_token"],
        lease_expires_at=_parse(r["lease_expires_at"]),
        artifact_digest=r["artifact_digest"],
        next_attempt_at=_parse(r["next_attempt_at"]),
        diagnostic=r["diagnostic"],
    )


def _canon(value: object) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python", exclude_none=False)
    return json.dumps(
        _encode_binary(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode()


_BYTES_TAG = "__customs_bytes_base64__"


def _encode_binary(value: object) -> object:
    """Recursively encode arbitrary bytes into deterministic tagged JSON values."""

    if isinstance(value, bytes):
        return {_BYTES_TAG: base64.b64encode(value).decode("ascii")}
    if isinstance(value, BaseModel):
        return _encode_binary(value.model_dump(mode="python", exclude_none=False))
    if isinstance(value, dict):
        return {str(key): _encode_binary(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode_binary(item) for item in value]
    return value


def _decanon(payload: bytes) -> object:
    """Decode canonical JSON, restoring tagged binary values byte-for-byte."""

    return _decode_binary(json.loads(payload))


def _decode_binary(value: object) -> object:
    if isinstance(value, dict):
        if set(value) == {_BYTES_TAG} and isinstance(value[_BYTES_TAG], str):
            return base64.b64decode(value[_BYTES_TAG], validate=True)
        return {key: _decode_binary(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode_binary(item) for item in value]
    return value


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(v: datetime) -> str:
    return v.astimezone(UTC).isoformat()


def _parse(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None
