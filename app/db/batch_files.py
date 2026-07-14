"""Concurrency-safe SQLite repository for uploaded batch documents."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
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
        "review_state_json": "TEXT",
    }
    _MUTABLE_COLUMNS = frozenset(_COLUMN_TYPES) - {"id", "session_id", "tenant_id"}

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
                    review_state_json TEXT
                )
                """
            )
            existing_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(batch_files)")
            }
            for column_name, column_type in self._COLUMN_TYPES.items():
                if column_name not in existing_columns:
                    connection.execute(
                        f"ALTER TABLE batch_files ADD COLUMN [{column_name}] {column_type}"
                    )
            connection.execute(
                "UPDATE batch_files SET session_id = 'legacy' WHERE session_id IS NULL"
            )
            connection.execute(
                "UPDATE batch_files SET tenant_id = 'default' WHERE tenant_id IS NULL"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_batch_files_tenant_session_id "
                "ON batch_files(tenant_id, session_id, id)"
            )

    def storage_policy(self) -> BatchFileStoragePolicy:
        """Return the effective SQLite concurrency and transaction policy."""

        with self._connection() as connection:
            journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
            busy_timeout_ms = int(
                connection.execute("PRAGMA busy_timeout").fetchone()[0]
            )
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

    def list_for_owner(
        self, session_id: str, *, tenant_id: str = "default"
    ) -> list[dict[str, object]]:
        """Return all files owned by one session, deterministically ordered."""

        if not session_id or not tenant_id:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM batch_files WHERE tenant_id = ? AND session_id = ? "
                "ORDER BY id",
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
                "SELECT * FROM batch_files "
                "WHERE id = ? AND tenant_id = ? AND session_id = ?",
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
        params = [*values.values(), row_id, tenant_id, session_id]
        with self._write_transaction() as connection:
            cursor = connection.execute(
                f"UPDATE batch_files SET {assignments} "
                "WHERE id = ? AND tenant_id = ? AND session_id = ?",
                params,
            )
            updated = cursor.rowcount == 1
        return updated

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
                "SELECT 1 FROM batch_files "
                "WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            ).fetchone()
            if target is None:
                return False
            connection.execute(
                "UPDATE batch_files SET is_primary = 0 "
                "WHERE tenant_id = ? AND session_id = ?",
                (tenant_id, session_id),
            )
            connection.execute(
                "UPDATE batch_files SET is_primary = 1 "
                "WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            )
        return True

    def delete_for_owner(
        self,
        session_id: str,
        row_id: int,
        *,
        tenant_id: str = "default",
    ) -> bool:
        """Delete one file only within its owner boundary."""

        if not session_id or not tenant_id:
            return False
        with self._write_transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM batch_files "
                "WHERE id = ? AND tenant_id = ? AND session_id = ?",
                (row_id, tenant_id, session_id),
            )
            deleted = cursor.rowcount == 1
        return deleted
