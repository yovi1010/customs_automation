"""Concurrency-safe SQLite repository for uploaded batch documents."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


class BatchFileStoragePolicy(BaseModel):
    """Observable SQLite concurrency and transaction settings."""

    journal_mode: str
    busy_timeout_ms: int = Field(gt=0)
    transaction_mode: str


class BatchFileDeletionReason(StrEnum):
    """Allowed content-free reasons for deleting a raw batch file."""

    OWNER_REQUEST = "owner_request"
    RETENTION_EXPIRED = "retention_expired"


class BatchFileDeletionTombstone(BaseModel):
    """Minimal audit record proving that raw file bytes were deleted."""

    tombstone_id: str
    file_id: int
    owner_id: str
    tenant_id: str
    content_sha256: str
    size_bytes: int
    deleted_at: datetime
    reason: BatchFileDeletionReason


class BatchFileRetentionRecord(BaseModel):
    """Content-free raw-file metadata used by coordinated retention."""

    file_id: int
    owner_id: str
    tenant_id: str
    checksum_sha256: str
    created_at: datetime
    last_accessed_at: datetime
    legal_hold: bool
    retention_protected: bool


class BatchFilePurgeOutboxRecord(BaseModel):
    """Durable content-free request for purging derived packet artifacts."""

    purge_id: str
    owner_id: str
    tenant_id: str
    file_ids: tuple[int, ...]
    source_sha256: tuple[str, ...]
    clear_owner_scope: bool
    reason: BatchFileDeletionReason
    attempt_count: int
    last_error_class: str | None = None
    created_at: datetime


class BatchFileDeletionIntent(BaseModel):
    """Durable, content-free coordinator record for cross-store deletion."""

    intent_id: str
    owner_id: str
    tenant_id: str
    file_ids: tuple[int, ...]
    job_ids: tuple[str, ...]
    reason: BatchFileDeletionReason
    expires_before: datetime | None = None
    attempt_count: int = 0
    last_error_class: str | None = None
    created_at: datetime


class BatchFileRepository:
    """Persist raw batch files without sharing connections across operations."""

    _COLUMN_TYPES: dict[str, str] = {
        "id": "INTEGER PRIMARY KEY",
        "filename": "TEXT",
        "content": "BLOB",
        "is_primary": "INTEGER",
        "session_id": "TEXT",
        "tenant_id": "TEXT",
        "checksum_sha256": "TEXT",
        "source_type": "TEXT",
        "upload_actor": "TEXT",
        "intake_job_id": "TEXT",
        "evidence_id": "TEXT",
        "mime_type": "TEXT",
        "size_bytes": "INTEGER",
        "storage_uri": "TEXT",
        "immutable_lineage_json": "TEXT",
        "ocr_artifact_ref_json": "TEXT",
        "ocr_review_draft_ref_json": "TEXT",
        "review_state_json": "TEXT",
        "created_at": "TEXT",
        "last_accessed_at": "TEXT",
        "legal_hold": "INTEGER NOT NULL DEFAULT 0",
    }
    _MUTABLE_COLUMNS = frozenset(_COLUMN_TYPES) - {
        "id",
        "session_id",
        "tenant_id",
        "created_at",
        "last_accessed_at",
        "legal_hold",
    }

    def __init__(
        self,
        path: str | Path,
        *,
        busy_timeout_ms: int = 5000,
    ) -> None:
        """Initialize schema and explicit SQLite concurrency policy.

        Args:
            path: SQLite database path.
            busy_timeout_ms: Maximum lock wait for each operation-local connection.

        Raises:
            ValueError: If the busy timeout is not positive.
        """

        if busy_timeout_ms <= 0:
            raise ValueError("busy_timeout_ms must be positive")
        self.path = Path(path)
        self.busy_timeout_ms = busy_timeout_ms
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection owned by exactly one repository operation."""

        connection = sqlite3.connect(
            self.path,
            timeout=self.busy_timeout_ms / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield one operation-local IMMEDIATE transaction."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()

    def _initialize(self) -> None:
        """Create or migrate the legacy FastLite table under a write lock."""

        with self._connection() as connection:
            deadline = time.monotonic() + (self.busy_timeout_ms / 1000)
            while True:
                try:
                    connection.execute("PRAGMA journal_mode = WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            connection.execute("PRAGMA synchronous = NORMAL")
        with self._write_transaction() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_files (
                    id INTEGER PRIMARY KEY,
                    filename TEXT,
                    content BLOB,
                    is_primary INTEGER,
                    session_id TEXT,
                    tenant_id TEXT,
                    checksum_sha256 TEXT,
                    source_type TEXT,
                    upload_actor TEXT,
                    intake_job_id TEXT,
                    evidence_id TEXT,
                    mime_type TEXT,
                    size_bytes INTEGER,
                    storage_uri TEXT,
                    immutable_lineage_json TEXT,
                    ocr_artifact_ref_json TEXT,
                    ocr_review_draft_ref_json TEXT,
                    review_state_json TEXT,
                    created_at TEXT,
                    last_accessed_at TEXT,
                    legal_hold INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            existing_columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(batch_files)")}
            for column_name, column_type in self._COLUMN_TYPES.items():
                if column_name not in existing_columns:
                    connection.execute(f"ALTER TABLE batch_files ADD COLUMN [{column_name}] {column_type}")
            connection.execute("UPDATE batch_files SET session_id = 'legacy' WHERE session_id IS NULL")
            connection.execute("UPDATE batch_files SET tenant_id = 'default' WHERE tenant_id IS NULL")
            initialized_at = _iso_utc(datetime.now(UTC))
            connection.execute(
                "UPDATE batch_files SET created_at = ? WHERE created_at IS NULL OR trim(created_at) = ''",
                (initialized_at,),
            )
            connection.execute(
                "UPDATE batch_files SET last_accessed_at = created_at "
                "WHERE last_accessed_at IS NULL OR trim(last_accessed_at) = ''"
            )
            connection.execute("UPDATE batch_files SET legal_hold = 0 WHERE legal_hold IS NULL")
            schema_statements = (
                """
                CREATE TABLE IF NOT EXISTS batch_file_job_refs (
                    file_id INTEGER NOT NULL,
                    job_id TEXT NOT NULL,
                    retention_protected INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (file_id, job_id),
                    FOREIGN KEY (file_id) REFERENCES batch_files(id) ON DELETE CASCADE
                );
                """,
                """
                CREATE TABLE IF NOT EXISTS batch_file_deletion_audit (
                    tombstone_id TEXT PRIMARY KEY,
                    file_id INTEGER NOT NULL,
                    owner_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    deleted_at TEXT NOT NULL,
                    reason TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS batch_file_purge_outbox (
                    purge_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    file_ids_json TEXT NOT NULL,
                    source_sha256_json TEXT NOT NULL,
                    clear_owner_scope INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    last_error_class TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS batch_file_deletion_intents (
                    intent_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    expires_before TEXT,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    last_error_class TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    aborted_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS batch_file_deletion_intent_files (
                    intent_id TEXT NOT NULL,
                    file_id INTEGER NOT NULL,
                    PRIMARY KEY (intent_id, file_id),
                    FOREIGN KEY (intent_id) REFERENCES batch_file_deletion_intents(intent_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS batch_file_deletion_intent_jobs (
                    intent_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    PRIMARY KEY (intent_id, job_id),
                    FOREIGN KEY (intent_id) REFERENCES batch_file_deletion_intents(intent_id)
                )
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_file_job_refs_job_id
                    ON batch_file_job_refs(job_id, file_id)
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_files_retention
                    ON batch_files(last_accessed_at, legal_hold, id)
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_files_checksum
                    ON batch_files(checksum_sha256, id)
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_file_deletion_owner
                    ON batch_file_deletion_audit(tenant_id, owner_id, deleted_at)
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_file_purge_pending
                    ON batch_file_purge_outbox(completed_at, created_at, purge_id)
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_file_deletion_intent_pending
                    ON batch_file_deletion_intents(completed_at, aborted_at, created_at)
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_file_deletion_intent_file
                    ON batch_file_deletion_intent_files(file_id, intent_id)
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_batch_file_deletion_intent_job
                    ON batch_file_deletion_intent_jobs(job_id, intent_id)
                """,
                """
                CREATE TRIGGER IF NOT EXISTS retention_block_raw_insert
                BEFORE INSERT ON batch_files
                WHEN EXISTS (
                    SELECT 1 FROM batch_file_deletion_intents AS intent
                    WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
                    AND intent.owner_id=NEW.session_id AND intent.tenant_id=NEW.tenant_id
                )
                BEGIN SELECT RAISE(ABORT, 'raw deletion is already prepared'); END
                """,
                """
                CREATE TRIGGER IF NOT EXISTS retention_block_raw_hold_update
                BEFORE UPDATE OF legal_hold ON batch_files
                WHEN EXISTS (
                    SELECT 1 FROM batch_file_deletion_intents AS intent
                    LEFT JOIN batch_file_deletion_intent_files AS root
                    ON root.intent_id=intent.intent_id
                    WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
                    AND (root.file_id=OLD.id OR (
                        intent.owner_id=OLD.session_id AND intent.tenant_id=OLD.tenant_id
                    ))
                )
                BEGIN SELECT RAISE(ABORT, 'raw deletion is already prepared'); END
                """,
                """
                CREATE TRIGGER IF NOT EXISTS retention_block_raw_touch_update
                BEFORE UPDATE OF last_accessed_at ON batch_files
                WHEN EXISTS (
                    SELECT 1 FROM batch_file_deletion_intents AS intent
                    LEFT JOIN batch_file_deletion_intent_files AS root
                    ON root.intent_id=intent.intent_id
                    WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
                    AND (root.file_id=OLD.id OR (
                        intent.owner_id=OLD.session_id AND intent.tenant_id=OLD.tenant_id
                    ))
                )
                BEGIN SELECT RAISE(ABORT, 'raw deletion is already prepared'); END
                """,
                """
                CREATE TRIGGER IF NOT EXISTS retention_block_raw_link_insert
                BEFORE INSERT ON batch_file_job_refs
                WHEN EXISTS (
                    SELECT 1 FROM batch_file_deletion_intents AS intent
                    LEFT JOIN batch_file_deletion_intent_files AS file_root
                    ON file_root.intent_id=intent.intent_id
                    LEFT JOIN batch_file_deletion_intent_jobs AS job_root
                    ON job_root.intent_id=intent.intent_id
                    WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
                    AND (file_root.file_id=NEW.file_id OR job_root.job_id=NEW.job_id)
                )
                BEGIN SELECT RAISE(ABORT, 'raw deletion is already prepared'); END
                """,
                """
                CREATE TRIGGER IF NOT EXISTS retention_block_raw_link_update
                BEFORE UPDATE ON batch_file_job_refs
                WHEN EXISTS (
                    SELECT 1 FROM batch_file_deletion_intents AS intent
                    LEFT JOIN batch_file_deletion_intent_files AS file_root
                    ON file_root.intent_id=intent.intent_id
                    LEFT JOIN batch_file_deletion_intent_jobs AS job_root
                    ON job_root.intent_id=intent.intent_id
                    WHERE intent.completed_at IS NULL AND intent.aborted_at IS NULL
                    AND (file_root.file_id=OLD.file_id OR job_root.job_id=OLD.job_id)
                )
                BEGIN SELECT RAISE(ABORT, 'raw deletion is already prepared'); END
                """,
            )
            for statement in schema_statements:
                connection.execute(statement)
            intent_columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(batch_file_deletion_intents)"
                )
            }
            if "expires_before" not in intent_columns:
                connection.execute(
                    "ALTER TABLE batch_file_deletion_intents "
                    "ADD COLUMN expires_before TEXT"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_batch_files_tenant_session_id ON batch_files(tenant_id, session_id, id)"
            )

    def storage_policy(self) -> BatchFileStoragePolicy:
        """Return the effective SQLite concurrency and transaction policy."""

        with self._connection() as connection:
            journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
            busy_timeout_ms = int(connection.execute("PRAGMA busy_timeout").fetchone()[0])
        return BatchFileStoragePolicy(
            journal_mode=journal_mode.lower(),
            busy_timeout_ms=busy_timeout_ms,
            transaction_mode="IMMEDIATE",
        )

    def insert(self, **values: object) -> dict[str, object]:
        """Insert one owner-scoped batch file and return the stored row."""

        session_id = str(values.get("session_id") or "").strip()
        if not session_id:
            raise ValueError("session_id is required for batch file insertion")
        tenant_id = str(values.get("tenant_id") or "default").strip()
        if not tenant_id:
            raise ValueError("tenant_id is required for batch file insertion")
        unknown = set(values) - set(self._COLUMN_TYPES)
        if unknown:
            raise ValueError(f"unsupported batch file columns: {sorted(unknown)}")
        insert_values = dict(values)
        insert_values.pop("id", None)
        insert_values["session_id"] = session_id
        insert_values["tenant_id"] = tenant_id
        created_at = _coerce_timestamp(insert_values.get("created_at"))
        last_accessed_at = _coerce_timestamp(insert_values.get("last_accessed_at"), fallback=created_at)
        insert_values["created_at"] = created_at
        insert_values["last_accessed_at"] = last_accessed_at
        insert_values["legal_hold"] = int(bool(insert_values.get("legal_hold", False)))
        columns = list(insert_values)
        placeholders = ", ".join("?" for _ in columns)
        quoted_columns = ", ".join(f"[{column}]" for column in columns)
        with self._write_transaction() as connection:
            cursor = connection.execute(
                f"INSERT INTO batch_files ({quoted_columns}) VALUES ({placeholders})",
                [insert_values[column] for column in columns],
            )
            if cursor.lastrowid is None:
                raise RuntimeError("batch file insert did not return a row ID")
            row_id = int(cursor.lastrowid)
            row = connection.execute(
                "SELECT * FROM batch_files WHERE id = ? AND session_id = ?",
                (row_id, session_id),
            ).fetchone()
        if row is None:
            raise RuntimeError("inserted batch file could not be reloaded")
        return dict(row)

    def list_for_owner(self, session_id: str, *, tenant_id: str = "default") -> list[dict[str, object]]:
        """Return all files owned by one session, deterministically ordered."""

        if not session_id or not tenant_id:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM batch_files WHERE tenant_id = ? AND session_id = ? ORDER BY id",
                (tenant_id, session_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_for_owner(
        self,
        session_id: str,
        row_id: int,
        *,
        tenant_id: str = "default",
    ) -> dict[str, object] | None:
        """Return one file only within its owner boundary."""

        if not session_id or not tenant_id:
            return None
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM batch_files WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def update_for_owner(
        self,
        session_id: str,
        row_id: int,
        values: Mapping[str, object],
        *,
        tenant_id: str = "default",
    ) -> bool:
        """Update mutable fields on one owner-scoped file."""

        if not session_id or not tenant_id or not values:
            return False
        unsupported = set(values) - self._MUTABLE_COLUMNS
        if unsupported:
            raise ValueError(f"unsupported mutable columns: {sorted(unsupported)}")
        assignments = ", ".join(f"[{column}] = ?" for column in values)
        accessed_at = _iso_utc(datetime.now(UTC))
        params = [*values.values(), accessed_at, row_id, tenant_id, session_id]
        with self._write_transaction() as connection:
            cursor = connection.execute(
                f"UPDATE batch_files SET {assignments}, last_accessed_at = ? "
                "WHERE id = ? AND tenant_id = ? AND session_id = ?",
                params,
            )
            updated = cursor.rowcount == 1
        return updated

    def update_many_for_owner(
        self,
        session_id: str,
        updates: Mapping[int, Mapping[str, object]],
        *,
        tenant_id: str = "default",
    ) -> bool:
        """Atomically update several owner-scoped batch file rows.

        No row is changed unless every target exists in the same tenant/owner
        scope and every requested column is mutable.
        """

        if not session_id or not tenant_id or not updates:
            return False
        normalized = tuple(
            sorted((int(row_id), dict(values)) for row_id, values in updates.items())
        )
        if any(row_id <= 0 or not values for row_id, values in normalized):
            return False
        unsupported = {
            column
            for _row_id, values in normalized
            for column in values
            if column not in self._MUTABLE_COLUMNS
        }
        if unsupported:
            raise ValueError(f"unsupported mutable columns: {sorted(unsupported)}")
        row_ids = tuple(row_id for row_id, _values in normalized)
        placeholders = ", ".join("?" for _ in row_ids)
        with self._write_transaction() as connection:
            matching_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM batch_files "
                    f"WHERE tenant_id = ? AND session_id = ? AND id IN ({placeholders})",
                    (tenant_id, session_id, *row_ids),
                ).fetchone()[0]
            )
            if matching_count != len(row_ids):
                return False
            accessed_at = _iso_utc(datetime.now(UTC))
            for row_id, values in normalized:
                assignments = ", ".join(f"[{column}] = ?" for column in values)
                cursor = connection.execute(
                    f"UPDATE batch_files SET {assignments}, last_accessed_at = ? "
                    "WHERE id = ? AND tenant_id = ? AND session_id = ?",
                    (*values.values(), accessed_at, row_id, tenant_id, session_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("batch file bulk update lost its owner scope")
        return True

    def set_primary_for_owner(
        self,
        session_id: str,
        row_id: int,
        *,
        tenant_id: str = "default",
    ) -> bool:
        """Atomically select exactly one primary file within an owner packet."""

        if not session_id or not tenant_id:
            return False
        with self._write_transaction() as connection:
            target = connection.execute(
                "SELECT 1 FROM batch_files WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            ).fetchone()
            if target is None:
                return False
            connection.execute(
                "UPDATE batch_files SET is_primary = 0, last_accessed_at = ? WHERE tenant_id = ? AND session_id = ?",
                (_iso_utc(datetime.now(UTC)), tenant_id, session_id),
            )
            connection.execute(
                "UPDATE batch_files SET is_primary = 1 WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            )
        return True

    def delete_for_owner(
        self,
        session_id: str,
        row_id: int,
        *,
        tenant_id: str = "default",
        reason: BatchFileDeletionReason = BatchFileDeletionReason.OWNER_REQUEST,
    ) -> bool:
        """Delete one unprotected file and retain a content-free tombstone."""

        if not session_id or not tenant_id:
            return False
        deletion_reason = BatchFileDeletionReason(reason)
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM batch_files WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            ).fetchone()
            if row is None or self._is_protected(connection, row_id):
                return False
            self._delete_row(connection, row, reason=deletion_reason)
            remaining = connection.execute(
                "SELECT 1 FROM batch_files WHERE tenant_id = ? AND session_id = ? LIMIT 1",
                (tenant_id, session_id),
            ).fetchone()
            self._enqueue_purge(
                connection,
                owner_id=session_id,
                tenant_id=tenant_id,
                rows=(row,),
                reason=deletion_reason,
                clear_owner_scope=remaining is None,
            )
        return True

    def clear_owner(
        self,
        session_id: str,
        *,
        tenant_id: str = "default",
        reason: BatchFileDeletionReason = BatchFileDeletionReason.OWNER_REQUEST,
    ) -> int:
        """Delete all unprotected raw files in exactly one owner scope."""

        if not session_id or not tenant_id:
            return 0
        deletion_reason = BatchFileDeletionReason(reason)
        with self._write_transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM batch_files WHERE tenant_id = ? AND session_id = ? ORDER BY id",
                (tenant_id, session_id),
            ).fetchall()
            removed = 0
            for row in rows:
                row_id = int(row["id"])
                if self._is_protected(connection, row_id):
                    continue
                self._delete_row(connection, row, reason=deletion_reason)
                removed += 1
            deleted_rows = tuple(
                row
                for row in rows
                if connection.execute(
                    "SELECT 1 FROM batch_files WHERE id = ?",
                    (int(row["id"]),),
                ).fetchone()
                is None
            )
            remaining = connection.execute(
                "SELECT 1 FROM batch_files WHERE tenant_id = ? AND session_id = ? LIMIT 1",
                (tenant_id, session_id),
            ).fetchone()
            self._enqueue_purge(
                connection,
                owner_id=session_id,
                tenant_id=tenant_id,
                rows=deleted_rows,
                reason=deletion_reason,
                clear_owner_scope=remaining is None,
            )
        return removed

    def delete_files_for_owner(
        self,
        session_id: str,
        file_ids: tuple[int, ...],
        *,
        tenant_id: str = "default",
        reason: BatchFileDeletionReason = BatchFileDeletionReason.OWNER_REQUEST,
    ) -> int:
        """Delete an exact set of unprotected owner files and queue derivative purge."""

        normalized_ids = tuple(sorted({int(file_id) for file_id in file_ids}))
        if not session_id or not tenant_id or not normalized_ids:
            return 0
        deletion_reason = BatchFileDeletionReason(reason)
        placeholders = ",".join("?" for _ in normalized_ids)
        with self._write_transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM batch_files WHERE tenant_id = ? AND session_id = ? "
                f"AND id IN ({placeholders}) ORDER BY id",
                (tenant_id, session_id, *normalized_ids),
            ).fetchall()
            deleted_rows: list[sqlite3.Row] = []
            for row in rows:
                row_id = int(row["id"])
                if self._is_protected(connection, row_id):
                    continue
                self._delete_row(connection, row, reason=deletion_reason)
                deleted_rows.append(row)
            remaining = connection.execute(
                "SELECT 1 FROM batch_files WHERE tenant_id = ? AND session_id = ? LIMIT 1",
                (tenant_id, session_id),
            ).fetchone()
            self._enqueue_purge(
                connection,
                owner_id=session_id,
                tenant_id=tenant_id,
                rows=tuple(deleted_rows),
                reason=deletion_reason,
                clear_owner_scope=remaining is None,
            )
        return len(deleted_rows)

    def cleanup_expired(self, cutoff: datetime) -> int:
        """Delete raw files last accessed before ``cutoff``, except held files."""

        cutoff_value = _iso_utc(cutoff)
        with self._write_transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM batch_files WHERE last_accessed_at < ? ORDER BY id",
                (cutoff_value,),
            ).fetchall()
            deleted_by_scope: dict[tuple[str, str], list[sqlite3.Row]] = {}
            for row in rows:
                row_id = int(row["id"])
                if self._is_protected(connection, row_id):
                    continue
                self._delete_row(
                    connection,
                    row,
                    reason=BatchFileDeletionReason.RETENTION_EXPIRED,
                )
                scope = (str(row["session_id"]), str(row["tenant_id"]))
                deleted_by_scope.setdefault(scope, []).append(row)
            for (owner_id, tenant_id), deleted_rows in deleted_by_scope.items():
                remaining = connection.execute(
                    "SELECT 1 FROM batch_files WHERE tenant_id = ? "
                    "AND session_id = ? LIMIT 1",
                    (tenant_id, owner_id),
                ).fetchone()
                self._enqueue_purge(
                    connection,
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                    rows=tuple(deleted_rows),
                    reason=BatchFileDeletionReason.RETENTION_EXPIRED,
                    clear_owner_scope=remaining is None,
                )
        return sum(len(rows) for rows in deleted_by_scope.values())

    def touch_owner(
        self,
        session_id: str,
        *,
        tenant_id: str = "default",
        accessed_at: datetime | None = None,
    ) -> int:
        """Refresh the retention access timestamp for one owner packet."""

        if not session_id or not tenant_id:
            return 0
        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_files SET last_accessed_at = ? WHERE tenant_id = ? AND session_id = ?",
                (_iso_utc(accessed_at or datetime.now(UTC)), tenant_id, session_id),
            )
        return cursor.rowcount

    def touch_files_for_owner(
        self,
        session_id: str,
        file_ids: tuple[int, ...],
        *,
        tenant_id: str = "default",
        accessed_at: datetime | None = None,
    ) -> int:
        """Refresh retention access for an exact owner-scoped file set."""

        normalized_ids = tuple(sorted({int(file_id) for file_id in file_ids}))
        if not session_id or not tenant_id or not normalized_ids:
            return 0
        placeholders = ",".join("?" for _ in normalized_ids)
        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_files SET last_accessed_at = ? "
                f"WHERE tenant_id = ? AND session_id = ? AND id IN ({placeholders})",
                (
                    _iso_utc(accessed_at or datetime.now(UTC)),
                    tenant_id,
                    session_id,
                    *normalized_ids,
                ),
            )
        return cursor.rowcount

    def set_legal_hold_for_owner(
        self,
        session_id: str,
        row_id: int,
        *,
        legal_hold: bool,
        tenant_id: str = "default",
    ) -> bool:
        """Set the source-level legal hold for one owner-scoped raw file."""

        if not session_id or not tenant_id:
            return False
        with self._write_transaction() as connection:
            if self._has_prepared_file_deletion(connection, row_id):
                raise ValueError("raw source deletion is already prepared")
            cursor = connection.execute(
                "UPDATE batch_files SET legal_hold = ? WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (int(legal_hold), row_id, tenant_id, session_id),
            )
        return cursor.rowcount == 1

    def link_to_job(
        self,
        session_id: str,
        row_id: int,
        job_id: str,
        *,
        tenant_id: str = "default",
        retention_protected: bool = False,
    ) -> bool:
        """Idempotently link one owner-scoped source file to a durable job."""

        normalized_job_id = job_id.strip()
        if not session_id or not tenant_id or not normalized_job_id:
            return False
        with self._write_transaction() as connection:
            exists = connection.execute(
                "SELECT 1 FROM batch_files WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            ).fetchone()
            if exists is None:
                return False
            connection.execute(
                "INSERT INTO batch_file_job_refs "
                "(file_id, job_id, retention_protected, created_at) VALUES(?,?,?,?) "
                "ON CONFLICT(file_id, job_id) DO UPDATE SET "
                "retention_protected = MAX(retention_protected, excluded.retention_protected)",
                (
                    row_id,
                    normalized_job_id,
                    int(retention_protected),
                    _iso_utc(datetime.now(UTC)),
                ),
            )
        return True

    def set_job_retention_protected(self, job_id: str, *, protected: bool) -> int:
        """Mirror a durable job's retention protection onto linked raw files."""

        normalized_job_id = job_id.strip()
        if not normalized_job_id:
            return 0
        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_file_job_refs SET retention_protected = ? WHERE job_id = ?",
                (int(protected), normalized_job_id),
            )
        return cursor.rowcount

    def unlink_job(self, job_id: str) -> int:
        """Remove raw-file references to a durable job that was deleted."""

        normalized_job_id = job_id.strip()
        if not normalized_job_id:
            return 0
        with self._write_transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM batch_file_job_refs WHERE job_id = ?",
                (normalized_job_id,),
            )
        return cursor.rowcount

    def linked_job_ids(
        self,
        session_id: str,
        row_id: int,
        *,
        tenant_id: str = "default",
    ) -> tuple[str, ...]:
        """Return durable job IDs linked to one owner-scoped source file."""

        if not session_id or not tenant_id:
            return ()
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT reference.job_id FROM batch_file_job_refs AS reference "
                "JOIN batch_files AS source ON source.id = reference.file_id "
                "WHERE source.id = ? AND source.tenant_id = ? AND source.session_id = ? "
                "ORDER BY reference.job_id",
                (row_id, tenant_id, session_id),
            ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def file_ids_for_job(
        self,
        job_id: str,
        *,
        owner_id: str,
        tenant_id: str = "default",
    ) -> tuple[int, ...]:
        """Return exact owner-scoped raw file IDs linked to one durable job."""

        normalized_job_id = job_id.strip()
        if not normalized_job_id or not owner_id or not tenant_id:
            return ()
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT source.id FROM batch_file_job_refs AS reference "
                "JOIN batch_files AS source ON source.id = reference.file_id "
                "WHERE reference.job_id = ? AND source.session_id = ? "
                "AND source.tenant_id = ? ORDER BY source.id",
                (normalized_job_id, owner_id, tenant_id),
            ).fetchall()
        return tuple(int(row[0]) for row in rows)

    def checksum_reference_count(self, checksum_sha256: str) -> int:
        """Return the number of retained raw files referencing a checksum."""

        normalized = checksum_sha256.strip()
        if not normalized:
            return 0
        with self._connection() as connection:
            return int(
                connection.execute(
                    "SELECT count(*) FROM batch_files WHERE checksum_sha256 = ?",
                    (normalized,),
                ).fetchone()[0]
            )

    def is_checksum_referenced(self, checksum_sha256: str) -> bool:
        """Return whether any retained raw file references a checksum."""

        return self.checksum_reference_count(checksum_sha256) > 0

    def deletion_tombstones(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[BatchFileDeletionTombstone, ...]:
        """Return deterministic content-free deletion audit records."""

        clauses: list[str] = []
        params: list[str] = []
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(owner_id)
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM batch_file_deletion_audit{where} ORDER BY deleted_at, tombstone_id",
                params,
            ).fetchall()
        return tuple(BatchFileDeletionTombstone.model_validate(dict(row)) for row in rows)

    def retention_inventory(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[BatchFileRetentionRecord, ...]:
        """Return content-free source records for coordinated retention."""

        clauses: list[str] = []
        params: list[str] = []
        if owner_id is not None:
            clauses.append("source.session_id = ?")
            params.append(owner_id)
        if tenant_id is not None:
            clauses.append("source.tenant_id = ?")
            params.append(tenant_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT source.id AS file_id, source.session_id AS owner_id, "
                "source.tenant_id, COALESCE(source.checksum_sha256, '') AS checksum_sha256, "
                "source.created_at, source.last_accessed_at, source.legal_hold, "
                "CASE WHEN EXISTS ("
                "SELECT 1 FROM batch_file_job_refs AS reference "
                "WHERE reference.file_id = source.id "
                "AND reference.retention_protected = 1"
                ") THEN 1 ELSE 0 END AS retention_protected "
                f"FROM batch_files AS source{where} ORDER BY source.tenant_id, source.session_id, source.id",
                params,
            ).fetchall()
        return tuple(
            BatchFileRetentionRecord(
                file_id=int(row["file_id"]),
                owner_id=str(row["owner_id"]),
                tenant_id=str(row["tenant_id"]),
                checksum_sha256=str(row["checksum_sha256"]),
                created_at=datetime.fromisoformat(str(row["created_at"])),
                last_accessed_at=datetime.fromisoformat(str(row["last_accessed_at"])),
                legal_hold=bool(row["legal_hold"]),
                retention_protected=bool(row["retention_protected"]),
            )
            for row in rows
        )

    def pending_purges(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[BatchFilePurgeOutboxRecord, ...]:
        """Return durable derivative-purge work not yet completed."""

        clauses = ["completed_at IS NULL"]
        params: list[str] = []
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(owner_id)
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM batch_file_purge_outbox WHERE "
                + " AND ".join(clauses)
                + " ORDER BY created_at, purge_id",
                params,
            ).fetchall()
        return tuple(
            BatchFilePurgeOutboxRecord(
                purge_id=str(row["purge_id"]),
                owner_id=str(row["owner_id"]),
                tenant_id=str(row["tenant_id"]),
                file_ids=tuple(int(value) for value in json.loads(row["file_ids_json"])),
                source_sha256=tuple(
                    str(value) for value in json.loads(row["source_sha256_json"])
                ),
                clear_owner_scope=bool(row["clear_owner_scope"]),
                reason=BatchFileDeletionReason(str(row["reason"])),
                attempt_count=int(row["attempt_count"]),
                last_error_class=(
                    str(row["last_error_class"])
                    if row["last_error_class"] is not None
                    else None
                ),
                created_at=datetime.fromisoformat(str(row["created_at"])),
            )
            for row in rows
        )

    def prepare_deletion_intent(
        self,
        intent_id: str,
        *,
        owner_id: str,
        tenant_id: str,
        file_ids: tuple[int, ...],
        job_ids: tuple[str, ...],
        reason: BatchFileDeletionReason,
        expires_before: datetime | None = None,
    ) -> BatchFileDeletionIntent:
        """Durably prepare exact raw/job roots before either store is mutated."""

        normalized_intent = intent_id.strip()
        normalized_files = tuple(sorted({int(file_id) for file_id in file_ids}))
        normalized_jobs = tuple(sorted({job_id.strip() for job_id in job_ids if job_id.strip()}))
        deletion_reason = BatchFileDeletionReason(reason)
        normalized_expiry = (
            _iso_utc(expires_before) if expires_before is not None else None
        )
        if not normalized_intent or not owner_id or not tenant_id:
            raise ValueError("deletion intent scope is required")
        with self._write_transaction() as connection:
            existing = connection.execute(
                "SELECT owner_id,tenant_id,reason,expires_before,completed_at,aborted_at "
                "FROM batch_file_deletion_intents WHERE intent_id = ?",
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
                persisted_files = tuple(
                    int(row[0])
                    for row in connection.execute(
                        "SELECT file_id FROM batch_file_deletion_intent_files "
                        "WHERE intent_id = ? ORDER BY file_id",
                        (normalized_intent,),
                    )
                )
                persisted_jobs = tuple(
                    str(row[0])
                    for row in connection.execute(
                        "SELECT job_id FROM batch_file_deletion_intent_jobs "
                        "WHERE intent_id = ? ORDER BY job_id",
                        (normalized_intent,),
                    )
                )
                if persisted_files != normalized_files or persisted_jobs != normalized_jobs:
                    raise ValueError("deletion intent roots changed")
            else:
                if normalized_files:
                    placeholders = ",".join("?" for _ in normalized_files)
                    rows = connection.execute(
                        "SELECT id,last_accessed_at FROM batch_files "
                        "WHERE session_id = ? AND tenant_id = ? "
                        f"AND id IN ({placeholders}) ORDER BY id",
                        (owner_id, tenant_id, *normalized_files),
                    ).fetchall()
                    if tuple(int(row[0]) for row in rows) != normalized_files:
                        raise ValueError("deletion intent raw roots are not accessible")
                    if normalized_expiry is not None and any(
                        str(row["last_accessed_at"]) >= normalized_expiry
                        for row in rows
                    ):
                        raise ValueError("retention snapshot changed")
                    linked_jobs = {
                        str(row[0])
                        for row in connection.execute(
                            "SELECT DISTINCT job_id FROM batch_file_job_refs "
                            f"WHERE file_id IN ({placeholders})",
                            normalized_files,
                        )
                    }
                    if not linked_jobs.issubset(set(normalized_jobs)):
                        raise ValueError("retention topology changed")
                    if any(
                        self._is_protected(connection, file_id)
                        for file_id in normalized_files
                    ):
                        raise ValueError("raw source is retention-protected")
                connection.execute(
                    "INSERT INTO batch_file_deletion_intents "
                    "(intent_id,owner_id,tenant_id,reason,expires_before,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        normalized_intent,
                        owner_id,
                        tenant_id,
                        deletion_reason.value,
                        normalized_expiry,
                        _iso_utc(datetime.now(UTC)),
                    ),
                )
                connection.executemany(
                    "INSERT INTO batch_file_deletion_intent_files(intent_id,file_id) VALUES(?,?)",
                    ((normalized_intent, file_id) for file_id in normalized_files),
                )
                connection.executemany(
                    "INSERT INTO batch_file_deletion_intent_jobs(intent_id,job_id) VALUES(?,?)",
                    ((normalized_intent, job_id) for job_id in normalized_jobs),
                )
        return next(
            intent
            for intent in self.pending_deletion_intents()
            if intent.intent_id == normalized_intent
        )

    def pending_deletion_intents(
        self,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> tuple[BatchFileDeletionIntent, ...]:
        """Return prepared cross-store deletions requiring completion."""

        clauses = ["intent.completed_at IS NULL", "intent.aborted_at IS NULL"]
        params: list[str] = []
        if owner_id is not None:
            clauses.append("intent.owner_id = ?")
            params.append(owner_id)
        if tenant_id is not None:
            clauses.append("intent.tenant_id = ?")
            params.append(tenant_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT intent.* FROM batch_file_deletion_intents AS intent WHERE "
                + " AND ".join(clauses)
                + " ORDER BY intent.created_at,intent.intent_id",
                params,
            ).fetchall()
            records: list[BatchFileDeletionIntent] = []
            for row in rows:
                file_ids = tuple(
                    int(item[0])
                    for item in connection.execute(
                        "SELECT file_id FROM batch_file_deletion_intent_files "
                        "WHERE intent_id = ? ORDER BY file_id",
                        (row["intent_id"],),
                    )
                )
                job_ids = tuple(
                    str(item[0])
                    for item in connection.execute(
                        "SELECT job_id FROM batch_file_deletion_intent_jobs "
                        "WHERE intent_id = ? ORDER BY job_id",
                        (row["intent_id"],),
                    )
                )
                records.append(
                    BatchFileDeletionIntent(
                        intent_id=str(row["intent_id"]),
                        owner_id=str(row["owner_id"]),
                        tenant_id=str(row["tenant_id"]),
                        file_ids=file_ids,
                        job_ids=job_ids,
                        reason=BatchFileDeletionReason(str(row["reason"])),
                        expires_before=(
                            datetime.fromisoformat(str(row["expires_before"]))
                            if row["expires_before"] is not None
                            else None
                        ),
                        attempt_count=int(row["attempt_count"]),
                        last_error_class=(
                            str(row["last_error_class"])
                            if row["last_error_class"] is not None
                            else None
                        ),
                        created_at=datetime.fromisoformat(str(row["created_at"])),
                    )
                )
        return tuple(records)

    def mark_deletion_intent_completed(self, intent_id: str) -> bool:
        """Mark a prepared cross-store deletion complete."""

        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_file_deletion_intents SET completed_at = ?, "
                "last_error_class = NULL WHERE intent_id = ? "
                "AND completed_at IS NULL AND aborted_at IS NULL",
                (_iso_utc(datetime.now(UTC)), intent_id),
            )
        return cursor.rowcount == 1

    def abort_deletion_intent(self, intent_id: str) -> bool:
        """Abort a prepare that could not acquire protection in both stores."""

        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_file_deletion_intents SET aborted_at = ? "
                "WHERE intent_id = ? AND completed_at IS NULL AND aborted_at IS NULL",
                (_iso_utc(datetime.now(UTC)), intent_id),
            )
        return cursor.rowcount == 1

    def mark_deletion_intent_failed(
        self,
        intent_id: str,
        *,
        error_class: str,
    ) -> bool:
        """Record safe retry metadata for a partially applied deletion."""

        safe_error_class = "".join(
            character
            for character in error_class
            if character.isascii() and (character.isalnum() or character in "._")
        )[:96] or "Exception"
        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_file_deletion_intents "
                "SET attempt_count = attempt_count + 1,last_error_class = ? "
                "WHERE intent_id = ? AND completed_at IS NULL AND aborted_at IS NULL",
                (safe_error_class, intent_id),
            )
        return cursor.rowcount == 1

    def deletion_intent_state(self, intent_id: str) -> str | None:
        """Return the durable coordinator state for one deletion intent."""

        with self._connection() as connection:
            row = connection.execute(
                "SELECT completed_at,aborted_at FROM batch_file_deletion_intents "
                "WHERE intent_id=?",
                (intent_id,),
            ).fetchone()
        if row is None:
            return None
        if row["completed_at"] is not None:
            return "completed"
        if row["aborted_at"] is not None:
            return "aborted"
        return "prepared"

    def enqueue_owner_purge(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        reason: BatchFileDeletionReason,
    ) -> str:
        """Queue owner-scoped cache purge when no raw row remains to carry it."""

        deletion_reason = BatchFileDeletionReason(reason)
        with self._write_transaction() as connection:
            return self._enqueue_purge(
                connection,
                owner_id=owner_id,
                tenant_id=tenant_id,
                rows=(),
                reason=deletion_reason,
                clear_owner_scope=True,
                force=True,
            )

    def mark_purge_completed(self, purge_id: str) -> bool:
        """Mark one purge request complete without removing its audit metadata."""

        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_file_purge_outbox SET completed_at = ?, "
                "last_error_class = NULL WHERE purge_id = ? AND completed_at IS NULL",
                (_iso_utc(datetime.now(UTC)), purge_id),
            )
        return cursor.rowcount == 1

    def mark_purge_failed(self, purge_id: str, *, error_class: str) -> bool:
        """Record a content-free failed purge attempt for deterministic retry."""

        safe_error_class = "".join(
            character
            for character in error_class
            if character.isascii() and (character.isalnum() or character in "._")
        )[:96] or "Exception"
        with self._write_transaction() as connection:
            cursor = connection.execute(
                "UPDATE batch_file_purge_outbox SET attempt_count = attempt_count + 1, "
                "last_error_class = ? WHERE purge_id = ? AND completed_at IS NULL",
                (safe_error_class, purge_id),
            )
        return cursor.rowcount == 1

    @staticmethod
    def _has_prepared_file_deletion(
        connection: sqlite3.Connection,
        row_id: int,
    ) -> bool:
        return (
            connection.execute(
                "SELECT 1 FROM batch_file_deletion_intent_files AS root "
                "JOIN batch_file_deletion_intents AS intent "
                "ON intent.intent_id = root.intent_id "
                "WHERE root.file_id = ? AND intent.completed_at IS NULL "
                "AND intent.aborted_at IS NULL LIMIT 1",
                (row_id,),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _is_protected(connection: sqlite3.Connection, row_id: int) -> bool:
        row = connection.execute(
            "SELECT legal_hold FROM batch_files WHERE id = ?",
            (row_id,),
        ).fetchone()
        if row is None or bool(row["legal_hold"]):
            return True
        return (
            connection.execute(
                "SELECT 1 FROM batch_file_job_refs WHERE file_id = ? AND retention_protected = 1 LIMIT 1",
                (row_id,),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _delete_row(
        connection: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        reason: BatchFileDeletionReason,
    ) -> None:
        content = bytes(row["content"] or b"")
        content_sha256 = hashlib.sha256(content).hexdigest()
        deleted_at = _iso_utc(datetime.now(UTC))
        identity = "|".join(
            (
                str(row["tenant_id"]),
                str(row["session_id"]),
                str(row["id"]),
                str(row["created_at"]),
                content_sha256,
            )
        )
        tombstone_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        connection.execute(
            "INSERT OR IGNORE INTO batch_file_deletion_audit "
            "(tombstone_id,file_id,owner_id,tenant_id,content_sha256,size_bytes,deleted_at,reason) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                tombstone_id,
                int(row["id"]),
                str(row["session_id"]),
                str(row["tenant_id"]),
                content_sha256,
                len(content),
                deleted_at,
                reason.value,
            ),
        )
        connection.execute("DELETE FROM batch_files WHERE id = ?", (int(row["id"]),))

    @staticmethod
    def _enqueue_purge(
        connection: sqlite3.Connection,
        *,
        owner_id: str,
        tenant_id: str,
        rows: tuple[sqlite3.Row, ...],
        reason: BatchFileDeletionReason,
        clear_owner_scope: bool,
        force: bool = False,
    ) -> str:
        """Persist one idempotent derivative purge inside the deletion transaction."""

        if not rows and not force:
            return ""
        file_ids = tuple(sorted(int(row["id"]) for row in rows))
        source_sha256 = tuple(
            sorted(
                {
                    hashlib.sha256(bytes(row["content"] or b"")).hexdigest()
                    for row in rows
                }
            )
        )
        created_at = _iso_utc(datetime.now(UTC))
        identity = json.dumps(
            {
                "owner_id": owner_id,
                "tenant_id": tenant_id,
                "file_ids": file_ids,
                "source_sha256": source_sha256,
                "created_at": tuple(str(row["created_at"]) for row in rows)
                or (created_at,),
                "reason": reason.value,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        purge_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        connection.execute(
            "INSERT OR IGNORE INTO batch_file_purge_outbox "
            "(purge_id,owner_id,tenant_id,file_ids_json,source_sha256_json,"
            "clear_owner_scope,reason,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                purge_id,
                owner_id,
                tenant_id,
                json.dumps(file_ids, separators=(",", ":")),
                json.dumps(source_sha256, separators=(",", ":")),
                int(clear_owner_scope),
                reason.value,
                created_at,
            ),
        )
        return purge_id


def _iso_utc(value: datetime) -> str:
    """Return one lexicographically sortable, timezone-aware UTC timestamp."""

    aware = value.astimezone(UTC)
    return aware.isoformat()


def _coerce_timestamp(value: object, *, fallback: str | None = None) -> str:
    """Normalize an optional repository timestamp to UTC ISO form."""

    if value is None or value == "":
        return fallback or _iso_utc(datetime.now(UTC))
    if isinstance(value, datetime):
        return _iso_utc(value)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return _iso_utc(parsed)
