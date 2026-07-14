"""Repository-level retention coverage for raw BATCH source documents."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from app.db.batch_files import (
    BatchFileDeletionReason,
    BatchFileRepository,
)

if TYPE_CHECKING:
    from pathlib import Path


SENSITIVE_CONTENT = b"ACME Product Sofia amount one thousand euro"


def _insert_source(
    repository: BatchFileRepository,
    *,
    owner_id: str,
    content: bytes = SENSITIVE_CONTENT,
    last_accessed_at: datetime | None = None,
) -> int:
    """Insert one synthetic raw source and return its repository ID."""

    row = repository.insert(
        filename="sensitive-commercial-invoice.pdf",
        content=content,
        is_primary=True,
        session_id=owner_id,
        tenant_id="default",
        checksum_sha256=hashlib.sha256(content).hexdigest(),
        source_type="invoice",
        upload_actor="synthetic-test",
        intake_job_id="intake-1",
        evidence_id=f"evidence-{owner_id}",
        mime_type="application/pdf",
        size_bytes=len(content),
        storage_uri="",
        immutable_lineage_json="{}",
        review_state_json="",
        last_accessed_at=last_accessed_at,
    )
    return int(row["id"])


def test_legacy_schema_migrates_retention_and_audit_substrate(tmp_path: Path) -> None:
    """Existing raw-upload databases gain safe retention fields and tables."""

    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE batch_files ("
            "id INTEGER PRIMARY KEY, filename TEXT, content BLOB, is_primary INTEGER, "
            "session_id TEXT)"
        )
        connection.execute(
            "INSERT INTO batch_files(filename,content,is_primary,session_id) VALUES(?,?,?,?)",
            ("legacy.pdf", b"legacy bytes", 1, "legacy-owner"),
        )

    repository = BatchFileRepository(path)
    row = repository.list_for_owner("legacy-owner")[0]

    assert row["created_at"]
    assert row["last_accessed_at"] == row["created_at"]
    assert row["legal_hold"] == 0
    with sqlite3.connect(path) as connection:
        table_names = {item[0] for item in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "batch_file_job_refs",
        "batch_file_deletion_audit",
        "batch_file_purge_outbox",
    } <= table_names


def test_expiry_skips_source_and_linked_job_holds_then_deletes_together(
    tmp_path: Path,
) -> None:
    """Source and mirrored job holds protect raw bytes from repository expiry."""

    repository = BatchFileRepository(tmp_path / "files.sqlite")
    old = datetime.now(UTC) - timedelta(days=1)
    source_held = _insert_source(repository, owner_id="source-held", last_accessed_at=old)
    job_held = _insert_source(repository, owner_id="job-held", last_accessed_at=old)
    assert repository.set_legal_hold_for_owner("source-held", source_held, legal_hold=True)
    assert repository.link_to_job("job-held", job_held, "job-protected", retention_protected=True)

    cutoff = datetime.now(UTC) - timedelta(hours=2)
    assert repository.cleanup_expired(cutoff) == 0
    assert repository.clear_owner("source-held") == 0
    assert repository.clear_owner("job-held") == 0
    assert repository.get_for_owner("source-held", source_held) is not None
    assert repository.get_for_owner("job-held", job_held) is not None

    assert repository.set_legal_hold_for_owner("source-held", source_held, legal_hold=False)
    assert repository.set_job_retention_protected("job-protected", protected=False) == 1
    assert repository.cleanup_expired(cutoff) == 2
    assert repository.cleanup_expired(cutoff) == 0
    assert len(repository.pending_purges()) == 2

    tombstones = repository.deletion_tombstones()
    assert len(tombstones) == 2
    assert {item.reason for item in tombstones} == {BatchFileDeletionReason.RETENTION_EXPIRED}


def test_owner_deletion_is_scoped_idempotent_and_reference_counted(
    tmp_path: Path,
) -> None:
    """Owner deletion cascades job refs and exposes remaining checksum references."""

    repository = BatchFileRepository(tmp_path / "files.sqlite")
    owner_a = _insert_source(repository, owner_id="owner-a")
    _insert_source(repository, owner_id="owner-b")
    checksum = hashlib.sha256(SENSITIVE_CONTENT).hexdigest()

    assert repository.link_to_job("owner-a", owner_a, "job-a")
    assert repository.link_to_job("owner-a", owner_a, "job-a")
    assert repository.link_to_job("owner-b", owner_a, "cross-owner") is False
    assert repository.linked_job_ids("owner-a", owner_a) == ("job-a",)
    assert repository.checksum_reference_count(checksum) == 2
    assert repository.is_checksum_referenced(checksum)

    assert repository.delete_for_owner("owner-a", owner_a)
    assert repository.delete_for_owner("owner-a", owner_a) is False
    assert repository.linked_job_ids("owner-a", owner_a) == ()
    assert repository.checksum_reference_count(checksum) == 1
    assert repository.clear_owner("owner-b") == 1
    assert repository.clear_owner("owner-b") == 0
    assert repository.checksum_reference_count(checksum) == 0
    assert repository.is_checksum_referenced(checksum) is False
    assert len(repository.deletion_tombstones()) == 2


def test_tombstone_is_content_free_and_reason_is_closed_set(tmp_path: Path) -> None:
    """Deletion audit never persists raw filename/text or caller-defined reasons."""

    repository = BatchFileRepository(tmp_path / "files.sqlite")
    row_id = _insert_source(repository, owner_id="opaque-owner")

    with pytest.raises(ValueError):
        repository.delete_for_owner(
            "opaque-owner",
            row_id,
            reason="ACME Product Sofia amount one thousand euro",  # type: ignore[arg-type]
        )
    assert repository.get_for_owner("opaque-owner", row_id) is not None
    assert repository.deletion_tombstones() == ()

    assert repository.delete_for_owner("opaque-owner", row_id)
    tombstone_payload = json.dumps(
        repository.deletion_tombstones()[0].model_dump(mode="json"),
        sort_keys=True,
    )
    for marker in (
        "ACME",
        "Product",
        "Sofia",
        "one thousand euro",
        "sensitive-commercial-invoice.pdf",
    ):
        assert marker not in tombstone_payload
    assert len(repository.deletion_tombstones()[0].content_sha256) == 64


def test_touch_owner_advances_all_source_expiry_timestamps(tmp_path: Path) -> None:
    """A packet-level access refresh prevents premature source expiry."""

    repository = BatchFileRepository(tmp_path / "files.sqlite")
    old = datetime.now(UTC) - timedelta(days=1)
    first = _insert_source(repository, owner_id="active-owner", last_accessed_at=old)
    second = _insert_source(
        repository,
        owner_id="active-owner",
        content=b"second synthetic document",
        last_accessed_at=old,
    )
    accessed_at = datetime.now(UTC)

    assert repository.touch_owner("active-owner", accessed_at=accessed_at) == 2
    assert repository.cleanup_expired(accessed_at - timedelta(hours=2)) == 0
    assert repository.get_for_owner("active-owner", first) is not None
    assert repository.get_for_owner("active-owner", second) is not None
