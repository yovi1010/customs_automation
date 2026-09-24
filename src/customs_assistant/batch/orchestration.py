"""Durable, resumable batch orchestration backed by SQLite."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
from collections.abc import Iterator, MutableMapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ValidationError

from customs_assistant.batch.document_intelligence.review_commands import ReviewRevisionConflict
from customs_assistant.batch.models import BatchJob, JobStatus, ProcessedLineItem

logger = logging.getLogger(__name__)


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


class BatchJobDeletionReason(StrEnum):
    """Allowed content-free reasons for deleting a durable batch job."""

    OWNER_REQUEST = "owner_request"
    RETENTION_EXPIRED = "retention_expired"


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


class UnreadableBatchJobError(ValueError):
    """Persisted job JSON does not match the current ``BatchJob`` schema."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        super().__init__(f"persisted batch job is unreadable: {job_id}")


class LeaseLostError(RuntimeError):
    """A worker no longer owns a stage lease."""


class ApprovalChangedError(RuntimeError):
    """The approved packet revision changed before a decision-stage commit."""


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
        CREATE TABLE IF NOT EXISTS retention_deletion_intents(intent_id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,tenant_id TEXT NOT NULL,reason TEXT NOT NULL,expires_before TEXT,created_at TEXT NOT NULL,completed_at TEXT,aborted_at TEXT);
        CREATE TABLE IF NOT EXISTS retention_deletion_intent_jobs(intent_id TEXT NOT NULL,job_id TEXT NOT NULL,PRIMARY KEY(intent_id,job_id),FOREIGN KEY(intent_id) REFERENCES retention_deletion_intents(intent_id));
        CREATE INDEX IF NOT EXISTS idx_retention_deletion_intent_pending ON retention_deletion_intents(completed_at,aborted_at,created_at);
        CREATE INDEX IF NOT EXISTS idx_retention_deletion_intent_job ON retention_deletion_intent_jobs(job_id,intent_id);
        CREATE TRIGGER IF NOT EXISTS retention_block_job_insert
        BEFORE INSERT ON batch_jobs
        WHEN EXISTS (
            SELECT 1 FROM retention_deletion_intents AS intent
            LEFT JOIN retention_deletion_intent_jobs AS root ON root.intent_id=intent.intent_id
            WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
            AND (root.job_id=NEW.job_id OR (intent.owner_id=NEW.owner_id AND intent.tenant_id=NEW.tenant_id))
        )
        BEGIN SELECT RAISE(ABORT, 'job deletion is already prepared'); END;
        CREATE TRIGGER IF NOT EXISTS retention_block_job_update
        BEFORE UPDATE ON batch_jobs
        WHEN EXISTS (
            SELECT 1 FROM retention_deletion_intents AS intent
            LEFT JOIN retention_deletion_intent_jobs AS root ON root.intent_id=intent.intent_id
            WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
            AND (root.job_id=OLD.job_id OR (intent.owner_id=OLD.owner_id AND intent.tenant_id=OLD.tenant_id))
        )
        BEGIN SELECT RAISE(ABORT, 'job deletion is already prepared'); END;
        CREATE TRIGGER IF NOT EXISTS retention_block_audit_insert
        BEFORE INSERT ON export_audit
        WHEN EXISTS (
            SELECT 1 FROM retention_deletion_intents AS intent
            JOIN retention_deletion_intent_jobs AS root ON root.intent_id=intent.intent_id
            WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
            AND root.job_id=NEW.job_id
        )
        BEGIN SELECT RAISE(ABORT, 'job deletion is already prepared'); END;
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
            deletion_intent_columns = {
                row["name"]
                for row in c.execute("PRAGMA table_info(retention_deletion_intents)")
            }
            if "expires_before" not in deletion_intent_columns:
                c.execute(
                    "ALTER TABLE retention_deletion_intents "
                    "ADD COLUMN expires_before TEXT"
                )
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
        return self._job_from_payload(key, r[0])

    def try_get(self, job_id: str) -> BatchJob | None:
        """Return a job, or ``None`` when it is missing or schema-incompatible."""

        try:
            return self[job_id]
        except (KeyError, UnreadableBatchJobError):
            return None

    @staticmethod
    def _job_from_payload(job_id: str, payload: str) -> BatchJob:
        try:
            return BatchJob.model_validate_json(payload)
        except ValidationError as exc:
            logger.debug("Persisted batch job is unreadable; skipping job_id=%s", job_id)
            raise UnreadableBatchJobError(job_id) from exc

    def __setitem__(self, key: str, value: BatchJob) -> None:
        if key != value.job_id:
            raise ValueError("key must match job_id")
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._assert_not_deleting(
                c,
                job_id=key,
                owner_id=value.owner_id,
                tenant_id=value.tenant_id,
            )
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
        if row is None:
            return None
        try:
            return self._job_from_payload(job_id, row[0])
        except UnreadableBatchJobError:
            return None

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
                self.delete_job(row[0], reason=BatchJobDeletionReason.OWNER_REQUEST)
            except ValueError:
                continue
            removed += 1
        return removed

    def __delitem__(self, key: str) -> None:
        self.delete_job(key, reason=BatchJobDeletionReason.OWNER_REQUEST)

    def delete_job(
        self,
        key: str,
        *,
        reason: BatchJobDeletionReason,
        intent_id: str | None = None,
    ) -> None:
        """Delete one unprotected job with a content-free tombstone."""

        deletion_reason = BatchJobDeletionReason(reason)
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT payload FROM batch_jobs WHERE job_id=?", (key,)).fetchone()
            if row is None:
                if intent_id is not None and self._intent_contains_job(c, intent_id, key):
                    return
                raise KeyError(key)
            job = BatchJob.model_validate_json(row["payload"])
            if intent_id is None:
                self._assert_not_deleting(
                    c,
                    job_id=key,
                    owner_id=job.owner_id,
                    tenant_id=job.tenant_id,
                )
            elif not self._intent_contains_job(c, intent_id, key):
                raise ValueError("job is not part of the prepared deletion")
            if self._retention_protected(c, key, job):
                raise ValueError("approved audit is retention-protected")
            c.execute("DELETE FROM stages WHERE job_id=?", (key,))
            c.execute("DELETE FROM artifact_scopes WHERE job_id=?", (key,))
            c.execute(
                "DELETE FROM export_audit WHERE job_id=? AND approved=0",
                (key,),
            )
            c.execute(
                "DELETE FROM artifacts WHERE NOT EXISTS (SELECT 1 FROM artifact_scopes WHERE artifact_scopes.digest=artifacts.digest)"
            )
            c.execute("DELETE FROM batch_jobs WHERE job_id=?", (key,))
            c.execute(
                "INSERT OR IGNORE INTO deletion_audit VALUES(?,?,?,?,?)",
                (key, job.owner_id, job.tenant_id, _iso(_now()), deletion_reason.value),
            )

    def delete_unlinked_reservation(
        self,
        job_id: str,
        *,
        owner_id: str,
        tenant_id: str,
    ) -> bool:
        """Compensate a just-created job that never linked to packet sources.

        An owner-wide prepare may have appeared after reservation insertion. This
        operation can bypass that owner guard only for a job that is not an
        intent root and has never accumulated work, audit, or approval state.
        """

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT payload FROM batch_jobs "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job_id, owner_id, tenant_id),
            ).fetchone()
            if row is None:
                return False
            if connection.execute(
                "SELECT 1 FROM retention_deletion_intent_jobs AS root "
                "JOIN retention_deletion_intents AS intent "
                "ON intent.intent_id=root.intent_id "
                "WHERE root.job_id=? AND intent.completed_at IS NULL "
                "AND intent.aborted_at IS NULL LIMIT 1",
                (job_id,),
            ).fetchone() is not None:
                raise ValueError("reservation is a prepared deletion root")
            if connection.execute(
                "SELECT 1 FROM stages WHERE job_id=? "
                "UNION SELECT 1 FROM artifact_scopes WHERE job_id=? "
                "UNION SELECT 1 FROM export_audit WHERE job_id=? LIMIT 1",
                (job_id, job_id, job_id),
            ).fetchone() is not None:
                raise ValueError("reservation already has durable work")
            job = BatchJob.model_validate_json(row["payload"])
            if job.packet_pipeline_started or self._retention_protected(
                connection,
                job_id,
                job,
            ):
                raise ValueError("reservation is no longer compensatable")
            connection.execute("DELETE FROM batch_jobs WHERE job_id=?", (job_id,))
            connection.execute(
                "INSERT OR IGNORE INTO deletion_audit VALUES(?,?,?,?,?)",
                (
                    job_id,
                    owner_id,
                    tenant_id,
                    _iso(_now()),
                    BatchJobDeletionReason.OWNER_REQUEST.value,
                ),
            )
        return True

    def is_retention_protected(self, job_id: str) -> bool:
        """Return whether legal hold or approved audit state protects a job."""

        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                return False
            job = BatchJob.model_validate_json(row["payload"])
            return self._retention_protected(connection, job_id, job)

    def prepare_deletion_intent(
        self,
        intent_id: str,
        *,
        owner_id: str,
        tenant_id: str,
        job_ids: tuple[str, ...],
        reason: BatchJobDeletionReason,
        expires_before: datetime | None = None,
    ) -> None:
        """Prepare job roots and prevent later saves or approvals."""

        normalized_intent = intent_id.strip()
        normalized_jobs = tuple(sorted({job_id.strip() for job_id in job_ids if job_id.strip()}))
        deletion_reason = BatchJobDeletionReason(reason)
        normalized_expiry = _iso(expires_before) if expires_before is not None else None
        if not normalized_intent or not owner_id or not tenant_id:
            raise ValueError("deletion intent scope is required")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT owner_id,tenant_id,reason,expires_before,completed_at,aborted_at "
                "FROM retention_deletion_intents WHERE intent_id=?",
                (normalized_intent,),
            ).fetchone()
            if existing is not None:
                if (
                    str(existing["owner_id"]) != owner_id
                    or str(existing["tenant_id"]) != tenant_id
                    or str(existing["reason"]) != deletion_reason.value
                    or existing["expires_before"] != normalized_expiry
                    or existing["completed_at"] is not None
                    or existing["aborted_at"] is not None
                ):
                    raise ValueError("deletion intent cannot be reused")
                persisted_jobs = tuple(
                    str(row[0])
                    for row in connection.execute(
                        "SELECT job_id FROM retention_deletion_intent_jobs "
                        "WHERE intent_id=? ORDER BY job_id",
                        (normalized_intent,),
                    )
                )
                if persisted_jobs != normalized_jobs:
                    raise ValueError("deletion intent roots changed")
                return
            for job_id in normalized_jobs:
                row = connection.execute(
                    "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                    (job_id, owner_id, tenant_id),
                ).fetchone()
                if row is None:
                    tombstone = connection.execute(
                        "SELECT 1 FROM deletion_audit WHERE job_id=? AND owner_id=? AND tenant_id=?",
                        (job_id, owner_id, tenant_id),
                    ).fetchone()
                    if tombstone is None:
                        raise ValueError("deletion intent job roots are not accessible")
                    continue
                job = BatchJob.model_validate_json(row["payload"])
                if expires_before is not None:
                    last_accessed = job.last_accessed
                    if last_accessed.tzinfo is None:
                        last_accessed = last_accessed.replace(tzinfo=UTC)
                    cutoff = expires_before
                    if cutoff.tzinfo is None:
                        cutoff = cutoff.replace(tzinfo=UTC)
                    if last_accessed >= cutoff:
                        raise ValueError("retention snapshot changed")
                if self._retention_protected(connection, job_id, job):
                    raise ValueError("approved audit is retention-protected")
                self._assert_not_deleting(
                    connection,
                    job_id=job_id,
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                )
            connection.execute(
                "INSERT INTO retention_deletion_intents "
                "(intent_id,owner_id,tenant_id,reason,expires_before,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (
                    normalized_intent,
                    owner_id,
                    tenant_id,
                    deletion_reason.value,
                    normalized_expiry,
                    _iso(_now()),
                ),
            )
            connection.executemany(
                "INSERT INTO retention_deletion_intent_jobs(intent_id,job_id) VALUES(?,?)",
                ((normalized_intent, job_id) for job_id in normalized_jobs),
            )

    def complete_deletion_intent(self, intent_id: str) -> bool:
        """Release job-store mutation guards after both roots are deleted."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                "UPDATE retention_deletion_intents SET completed_at=? "
                "WHERE intent_id=? AND completed_at IS NULL AND aborted_at IS NULL",
                (_iso(_now()), intent_id),
            )
        return cursor.rowcount == 1

    def abort_deletion_intent(self, intent_id: str) -> bool:
        """Release job-store guards when prepare fails before deletion begins."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                "UPDATE retention_deletion_intents SET aborted_at=? "
                "WHERE intent_id=? AND completed_at IS NULL AND aborted_at IS NULL",
                (_iso(_now()), intent_id),
            )
        return cursor.rowcount == 1

    def pending_deletion_intent_ids(self) -> tuple[str, ...]:
        """Return job-store prepares still guarding mutations."""

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT intent_id FROM retention_deletion_intents "
                "WHERE completed_at IS NULL AND aborted_at IS NULL ORDER BY created_at,intent_id"
            ).fetchall()
        return tuple(str(row[0]) for row in rows)

    @staticmethod
    def _intent_contains_job(
        connection: sqlite3.Connection,
        intent_id: str,
        job_id: str,
    ) -> bool:
        return (
            connection.execute(
                "SELECT 1 FROM retention_deletion_intent_jobs AS root "
                "JOIN retention_deletion_intents AS intent ON intent.intent_id=root.intent_id "
                "WHERE root.intent_id=? AND root.job_id=? AND intent.completed_at IS NULL "
                "AND intent.aborted_at IS NULL",
                (intent_id, job_id),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _assert_not_deleting(
        connection: sqlite3.Connection,
        *,
        job_id: str,
        owner_id: str,
        tenant_id: str,
    ) -> None:
        if connection.execute(
            "SELECT 1 FROM retention_deletion_intents AS intent "
            "LEFT JOIN retention_deletion_intent_jobs AS root "
            "ON root.intent_id=intent.intent_id "
            "WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL "
            "AND ((root.job_id=?) OR (intent.owner_id=? AND intent.tenant_id=?)) LIMIT 1",
            (job_id, owner_id, tenant_id),
        ).fetchone() is not None:
            raise ValueError("job deletion is already prepared")

    @staticmethod
    def _retention_protected(
        connection: sqlite3.Connection,
        job_id: str,
        job: BatchJob,
    ) -> bool:
        ledger = job.packet_snapshot_ledger
        return bool(
            connection.execute(
                "SELECT 1 FROM export_audit WHERE job_id=? AND approved=1",
                (job_id,),
            ).fetchone()
            or (ledger is not None and ledger.active_approval is not None)
            or job.legal_hold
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
            commands = job.packet_review_command_log.commands if job.packet_review_command_log else []
            if (commands and commands[-1].reason == "explicit_draft_review_confirmation"
                    and persisted.provisional_decision_preview != job.provisional_decision_preview):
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

    def save_item(
        self, job: BatchJob, *, item_index: int,
        expected_item: ProcessedLineItem | None = None,
    ) -> bool:
        """Replace an item, rejecting stale lookup results when an expected item is supplied."""

        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job.job_id, job.owner_id, job.tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("batch job is not accessible")
            from customs_assistant.batch.provisional_decision import preview_view, retain_preview_edits
            stored = BatchJob.model_validate_json(row["payload"])
            persisted = preview_view(stored)
            if (
                item_index < 0
                or item_index >= len(job.items)
                or item_index >= len(persisted.items)
            ):
                raise IndexError("batch item is not available")
            persisted_item = persisted.items[item_index]
            incoming_item = job.items[item_index]
            if expected_item is not None and (
                persisted_item.model_dump() != expected_item.model_dump()
                or persisted.regulatory_context != job.regulatory_context
                or persisted.regulatory_effective_date != job.regulatory_effective_date
                or persisted.packet_snapshot_ledger != job.packet_snapshot_ledger
            ):
                return False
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
            from customs_assistant.batch.declaration_classification import synchronize_manual_classification
            synchronize_manual_classification(persisted, item_index=item_index)
            persisted = retain_preview_edits(stored, persisted)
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

    def save_draft_values(self, job: BatchJob, *, expected_job: BatchJob) -> bool:
        """Atomically replace reviewed draft values across all invoice lines."""
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job.job_id, job.owner_id, job.tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("batch job is not accessible")
            from customs_assistant.batch.provisional_decision import preview_view, retain_preview_edits
            stored = BatchJob.model_validate_json(row["payload"])
            persisted = preview_view(stored)
            if (persisted.items != expected_job.items
                    or persisted.regulatory_context != expected_job.regulatory_context
                    or persisted.regulatory_effective_date != expected_job.regulatory_effective_date
                    or persisted.packet_snapshot_ledger != expected_job.packet_snapshot_ledger):
                return False
            if len(persisted.items) != len(job.items) or any(
                not _same_processed_source(before, after)
                or (before.source_line_id, before.line_id, before.line_number) != (after.source_line_id, after.line_id, after.line_number)
                for before, after in zip(persisted.items, job.items)
            ):
                raise ValueError("batch item identity changed")
            for before, after in zip(persisted.items, job.items):
                before.draft_valuation_state = after.draft_valuation_state
                before.draft_valuation_override_records = after.draft_valuation_override_records
                before.customs_value = after.customs_value
                before.duty_amount = after.duty_amount
                before.user_edited = after.user_edited
            persisted = retain_preview_edits(stored, persisted)
            c.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=? WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (persisted.model_dump_json(exclude_none=False), _iso(_now()), job.job_id, job.owner_id, job.tenant_id),
            )
        return True

    def clear_unprotected(self) -> int:
        removed = 0
        for job_id in list(self):
            try:
                self.delete_job(
                    job_id,
                    reason=BatchJobDeletionReason.OWNER_REQUEST,
                )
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
            try:
                job = self[job_id]
            except UnreadableBatchJobError:
                continue
            last_accessed = job.last_accessed
            if last_accessed.tzinfo is None:
                last_accessed = last_accessed.astimezone(UTC)
            if last_accessed >= cutoff:
                continue
            try:
                self.delete_job(
                    job_id,
                    reason=BatchJobDeletionReason.RETENTION_EXPIRED,
                )
            except ValueError:
                continue
            removed += 1
        return removed

    def record_audit(self, audit_id: str, job_id: str, payload: dict[str, object], *, approved: bool) -> None:
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute(
                "SELECT 1 FROM batch_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone() is None:
                raise KeyError(job_id)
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

    def commit_approved_decision(
        self,
        a: StageAttempt,
        output: object,
        *,
        job: BatchJob,
        approval_id: str,
        snapshot_id: str,
        snapshot_sha256: str,
    ) -> StageAttempt:
        """Atomically commit decisions only while the bound approval is current."""

        if job.job_id != a.job_id:
            raise ValueError("stage attempt does not belong to batch job")
        payload = _canon(output)
        digest = hashlib.sha256(payload).hexdigest()
        now = _iso(_now())
        with self.repository._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._owner(connection, a)
            row = connection.execute(
                "SELECT payload FROM batch_jobs WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (job.job_id, job.owner_id, job.tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("batch job is not accessible")
            persisted = BatchJob.model_validate_json(row["payload"])
            ledger = persisted.packet_snapshot_ledger
            active = ledger.active_approval if ledger is not None else None
            if (
                persisted.status
                not in {JobStatus.AWAITING_REVIEW, JobStatus.PROCESSING}
                or active is None
                or active.approval_id != approval_id
                or active.snapshot_id != snapshot_id
                or active.snapshot_sha256 != snapshot_sha256
            ):
                raise ApprovalChangedError(
                    "approved packet revision changed before decision commit"
                )
            job.items = _preserve_manual_draft_overrides(
                persisted.items,
                job.items,
            )
            connection.execute(
                "INSERT OR IGNORE INTO artifacts VALUES(?,?,?)",
                (digest, payload, now),
            )
            connection.execute(
                "INSERT OR IGNORE INTO artifact_scopes(digest,job_id) VALUES(?,?)",
                (digest, a.job_id),
            )
            updated = connection.execute(
                "UPDATE batch_jobs SET payload=?,updated_at=? "
                "WHERE job_id=? AND owner_id=? AND tenant_id=?",
                (
                    job.model_dump_json(exclude_none=False),
                    now,
                    job.job_id,
                    job.owner_id,
                    job.tenant_id,
                ),
            )
            if not updated.rowcount:
                raise PermissionError("batch job is not accessible")
            connection.execute(
                "UPDATE stages SET state=?,artifact_digest=?,lease_token=NULL,"
                "lease_expires_at=NULL,updated_at=? "
                "WHERE job_id=? AND stage=? AND input_key=?",
                (
                    StageState.COMPLETED,
                    digest,
                    now,
                    a.job_id,
                    a.stage,
                    a.input_key,
                ),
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


def _preserve_manual_draft_overrides(
    persisted_items: list[ProcessedLineItem],
    refreshed_items: list[ProcessedLineItem],
) -> list[ProcessedLineItem]:
    """Carry attributable reviewer overrides across an approval-bound refresh.

    A worker may start before a reviewer changes one displayed line. The
    approval is still current in that case, so committing its result must not
    overwrite the later reviewer-owned values. Matching is strictly by the
    source-row identity introduced for reviewed Draft rows; ambiguous or
    legacy-unidentified rows are left untouched.
    """

    persisted_by_identity = _unique_processed_items_by_source_identity(persisted_items)
    refreshed: list[ProcessedLineItem] = []
    for item in refreshed_items:
        identity = _processed_source_identity(item)
        prior = persisted_by_identity.get(identity) if identity is not None else None
        refreshed.append(
            _apply_manual_draft_override_values(item, prior)
            if prior is not None
            else item
        )
    return refreshed


def _unique_processed_items_by_source_identity(
    items: list[ProcessedLineItem],
) -> dict[str, ProcessedLineItem]:
    """Return only source identities that map to exactly one persisted row."""

    by_identity: dict[str, list[ProcessedLineItem]] = {}
    for item in items:
        identity = _processed_source_identity(item)
        if identity is not None:
            by_identity.setdefault(identity, []).append(item)
    return {
        identity: rows[0]
        for identity, rows in by_identity.items()
        if len(rows) == 1
    }


def _processed_source_identity(item: ProcessedLineItem) -> str | None:
    """Return the exact stable identity usable for a refresh-time merge."""

    source_line_id = str(item.source_line_id or "").strip()
    if source_line_id:
        return f"source:{source_line_id}"
    line_id = str(item.line_id or "").strip()
    return f"line:{line_id}" if line_id else None


def _apply_manual_draft_override_values(
    refreshed: ProcessedLineItem,
    prior: ProcessedLineItem,
) -> ProcessedLineItem:
    """Apply only explicitly recorded reviewer-owned line values.

    This is intentionally not an origin-precedence engine. It preserves the
    existing per-line audit records and their exact source identity so ABF-006
    can later define packet-default versus line-origin precedence separately.
    """

    origin_records = list(prior.origin_override_records)
    valuation_records = list(prior.valuation_override_records)
    draft_records = list(prior.draft_valuation_override_records)
    field_paths = {record.field_path for record in (*origin_records, *valuation_records, *draft_records)}
    if not field_paths:
        return refreshed
    updates: dict[str, object] = {
        "user_edited": prior.user_edited or refreshed.user_edited,
        "origin_override_records": origin_records,
        "valuation_override_records": valuation_records,
        "draft_valuation_override_records": draft_records,
    }
    if draft_records:
        updates["draft_valuation_state"] = prior.draft_valuation_state
    if field_paths & {
        "draft_valuation_state.invoice_amount", "draft_valuation_state.invoice_eur",
    }:
        # A worker can still carry values calculated before the invoice edit.
        # Preserve the persisted invalidation, or a later explicit filing edit.
        updates["customs_value"] = prior.customs_value
        updates["duty_amount"] = prior.duty_amount
        updates["duty_amount_override"] = prior.duty_amount_override
    if "origin_country" in field_paths:
        updates["origin_country"] = prior.origin_country
    if "taric_code" in field_paths:
        updates["taric_code"] = prior.taric_code
        updates["classification_candidate_confirmed"] = prior.classification_candidate_confirmed
    if "customs_value" in field_paths:
        updates["customs_value"] = prior.customs_value
    if "duty_rate_override" in field_paths:
        updates.update(
            {
                "duty_rate": prior.duty_rate,
                "duty_rate_override": prior.duty_rate_override,
                "duty_amount": prior.duty_amount,
                "duty_amount_override": prior.duty_amount_override,
                "duty_treatment_review_required": prior.duty_treatment_review_required,
            }
        )
    return refreshed.model_copy(update=updates, deep=True)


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
